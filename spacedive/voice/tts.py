"""Text to speech: how Spacedive talks back.

Pick the engine with SPACEDIVE_TTS (or TTS_ENGINE; SPACEDIVE_VOICE also works when it names an engine):

  auto        default. ElevenLabs if ELEVENLABS_API_KEY is set, else Kokoro if installed, else Piper if
              installed, else `say`. Each reply goes to the first of these that speaks its language.
  say         macOS built-in voices. Free, offline, every language you have a voice for.
  kokoro      Kokoro-82M (Apache-2.0), on this Mac. English, French, Italian, Spanish, Portuguese, Hindi.
              No German: German replies use `say` (or Piper). `spacedive voice install kokoro`.
  piper       Piper (GPL-3.0 program, MIT/CC0 voices), on this Mac. German, French, Italian, English, Spanish.
              `spacedive voice install piper`.
  openrouter  Hosted, uses the OpenRouter key you already have. Default model Microsoft MAI-Voice-2.1-Flash,
              $15 per million characters, native voices for German, French, Italian and 20 more.
  elevenlabs  Hosted ElevenLabs Flash v2.5, needs ELEVENLABS_API_KEY.
  gradium     Hosted Gradium, needs GRADIUM_API_KEY. 20,000 characters a month free (about 200 replies), then
              $36-50 per million. 15 languages incl. German, French, Italian.

auto order: ElevenLabs (key) → Gradium (key) → Kokoro → Piper → `say`. The OpenRouter voice ($15 per million, on the
model key) is never picked on its own: SPACEDIVE_TTS=openrouter turns it on.

Local mode (SPACEDIVE_LOCAL=1) never uses a hosted engine: replies stay on this Mac.
Replies are cleaned for the ear (spacedive/voice/speech_text.py) and spoken sentence by sentence: the first sentence
plays while the next ones are made (`Speaker.say_stream` also takes a reply that is still being written).
A hosted engine gets SPACEDIVE_TTS_TIMEOUT (8 s) per sentence. A short hiccup (429, 5xx, lost connection, empty
audio) is tried once more after 250 ms; otherwise the next engine speaks that sentence and the hosted one is tried
again on the next. Two failures in a row rest it for 60 s (SPACEDIVE_TTS_REST). A refused key or a wrong voice ID or
model (401, 402, 403, 404, 422) turns it off for the session and the user is told once. Errors go to the app log.
Anything that fails falls back to `say`. A basic (robotic) macOS voice stays silent unless SPACEDIVE_TALK=all
(spacedive/voice/talk.py): the caption shows the reply. Premium/Enhanced macOS voices, Kokoro, Piper and hosted ones speak.

Every synthesized phrase is cached on disk keyed by (engine, voice, language, model, speed, text),
so repeats ("Done.", "Opening Chrome.") play instantly. `interrupt()` stops a reply (barge-in).
"""
from __future__ import annotations

import array
import hashlib
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Iterator

import httpx

from spacedive import applog, config
from spacedive.voice import speech_text

CACHE_DIR = Path(os.environ.get("SPACEDIVE_TTS_CACHE", Path.home() / ".cache" / "spacedive" / "tts"))

ENGINES = ("say", "kokoro", "piper", "openrouter", "elevenlabs", "gradium")
HOSTED = frozenset({"openrouter", "elevenlabs", "gradium"})

# ------------------------------------------------------------------ settings

KOKORO_DIR = Path(os.environ.get("KOKORO_DIR", config.DATA / "models" / "kokoro"))
KOKORO_MODEL = "kokoro-v1.0.onnx"
KOKORO_VOICES_FILE = "voices-v1.0.bin"
KOKORO_VOICE = os.environ.get("KOKORO_VOICE", "af_heart")  # English voice; others in KOKORO_BY_LANG
KOKORO_SPEED = float(os.environ.get("KOKORO_SPEED", "1.05"))
# language → (espeak language for kokoro_onnx, default voice). German is not in Kokoro v1.0.
KOKORO_BY_LANG = {
    "fr": ("fr-fr", "ff_siwis"),
    "it": ("it", "if_sara"),
    "es": ("es", "ef_dora"),
    "pt": ("pt-br", "pf_dora"),
    "hi": ("hi", "hf_alpha"),
}

PIPER_DIR = Path(os.environ.get("PIPER_DIR", config.DATA / "models" / "piper"))
PIPER_TOOLS = config.DATA / "tools"  # `spacedive voice install piper` puts the piper program here
# language → voice file name (rhasspy/piper-voices). Override one with PIPER_VOICE_<LANG>.
PIPER_BY_LANG = {
    "de": "de_DE-thorsten-medium",
    "fr": "fr_FR-siwis-medium",
    "it": "it_IT-paola-medium",
    "en": "en_GB-alan-medium",
    "es": "es_ES-davefx-medium",
}

ELEVEN_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
GRADIUM_KEY = os.environ.get("GRADIUM_API_KEY", "")
GRADIUM_URL = os.environ.get("GRADIUM_URL", "https://api.gradium.ai/api/speech/tts")
# A voice per language: GRADIUM_VOICE_<LANG> (e.g. GRADIUM_VOICE_DE), else GRADIUM_VOICE, else the docs' default voice.
GRADIUM_VOICE = os.environ.get("GRADIUM_VOICE", "Bla6SbVMczYnOhfK")
PERSONA = os.environ.get("PERSONA", "plain")  # plain (default) | alfred | cowboy
# ElevenLabs premade voices: George = warm British narrator (Alfred), Bill = old American male (cowboy)
_ELEVEN_DEFAULTS = {"alfred": "JBFqnCBsd6RMkjVDRZzb", "cowboy": "pqHfZKP75CvOlQylNhV4", "plain": "JBFqnCBsd6RMkjVDRZzb"}
ELEVEN_VOICE = os.environ.get("ELEVENLABS_VOICE_ID", _ELEVEN_DEFAULTS.get(PERSONA, _ELEVEN_DEFAULTS["alfred"]))
_VOICE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def eleven_voice_ok(voice: str | None = None) -> bool:
    """A voice ID is letters, digits, - and _ (at most 128): anything else would change the request URL."""
    return bool(_VOICE_ID.fullmatch(ELEVEN_VOICE if voice is None else voice))


ELEVEN_MODEL = os.environ.get("ELEVENLABS_MODEL", "eleven_flash_v2_5")  # multilingual, 32 languages
ELEVEN_SPEED = os.environ.get("ELEVENLABS_SPEED", "1.1")

OPENROUTER_URL = "https://openrouter.ai/api/v1/audio/speech"
OPENROUTER_MODEL = os.environ.get("SPACEDIVE_OPENROUTER_TTS_MODEL", "microsoft/mai-voice-2.1-flash")
_MAI = ":MAI-Voice-2.1-Flash"
# One native voice per language for the default model (checked against GET /audio/speech/models, 14 Dec 2026).
OPENROUTER_VOICES = {
    "microsoft/mai-voice-2.1-flash": {
        "en": "en-GB-Harry" + _MAI, "de": "de-DE-Klaus" + _MAI, "fr": "fr-FR-Marc" + _MAI, "it": "it-IT-Luca" + _MAI,
        "es": "es-ES-Marta" + _MAI, "pt": "pt-PT-Rui" + _MAI, "nl": "nl-NL-Sander" + _MAI, "pl": "pl-PL-Grant" + _MAI,
        "sv": "sv-SE-Grant" + _MAI, "da": "da-DK-Grant" + _MAI, "fi": "fi-FI-Grant" + _MAI, "nb": "nb-NO-Grant" + _MAI,
        "cs": "cs-CZ-Grant" + _MAI, "hu": "hu-HU-Bence" + _MAI, "ro": "ro-RO-Andrei" + _MAI, "ru": "ru-RU-Lev" + _MAI,
        "tr": "tr-TR-Aydin" + _MAI, "hi": "hi-IN-Arjun" + _MAI, "id": "id-ID-Grant" + _MAI, "ko": "ko-KR-Junho" + _MAI,
        "th": "th-TH-Krit" + _MAI, "vi": "vi-VN-Grant" + _MAI, "zh": "zh-CN-Wei" + _MAI,
    },
    "x-ai/grok-voice-tts-1.0": {"*": "rex"},  # one voice, detects the language itself
    "elevenlabs/eleven-flash-v2.5": {"*": "george"},
    "deepgram/aura-2": {"en": "aura-2-arcas-en", "de": "aura-2-julius-de", "fr": "aura-2-hector-fr", "it": "aura-2-cesare-it",
                        "es": "aura-2-alvaro-es", "nl": "aura-2-sander-nl"},
    "hexgrad/kokoro-82m": {"en": "bm_george", "fr": "ff_siwis", "it": "im_nicola", "es": "em_alex", "pt": "pm_alex", "hi": "hm_omega"},
}

# Phrases worth having on disk before the first command (hosted engines only; they cost a request).
PREWARM = ["At your service, sir.", "Ready when you are, sir.", "Done, sir.", "Very good, sir.", "As you wish.", "Quite so.",
           "I'm afraid I didn't quite catch that, sir.", "Beg your pardon, sir?", "Ready.", "Done.", "Bye.", "Not sure what you meant.", "That failed.",
           "I don't see that app.", "Louder.", "Quieter.", "Muted.", "Unmuted.",
           "Screenshot saved to the desktop.", "Opening Google Chrome.", "Opening Cursor.",
           "Opening youtube.", "Opening Finder.", "Close tab or window.", "Copy.", "Paste.",
           "Undo.", "Select all.", "Enter.", "Reload.", "New tab.", "Locking."]

# What `spacedive voice` shows. Prices from the official pages, latency measured on an M4 Pro, 14 Dec 2026
# (see docs/round3/voice.md for the sources and the method).
ENGINE_INFO = {
    "say": {"where": "this Mac (built in)", "price": "free", "languages": "every language you have a macOS voice for",
            "latency": "speaks live, no file (0.4-0.75 s to render a whole reply)", "size": "built in"},
    "kokoro": {"where": "this Mac, open source (Apache-2.0)", "price": "free", "languages": "en fr it es pt hi (no German)",
               "latency": "0.3-0.6 s per short sentence, 0.9-1.2 s for the first", "size": "354 MB"},
    "piper": {"where": "this Mac, open source (GPL-3.0 program, MIT/CC0 voices)", "price": "free",
              "languages": "de fr it en es (one voice file each)", "latency": "0.3 s per short sentence", "size": "60 MB + 63 MB per language"},
    "openrouter": {"where": "hosted, your OpenRouter key", "price": "$15 per 1M characters (about 45 cents per 1000 short replies)",
                   "languages": "23 incl. de fr it", "latency": "0.35 s to first audio, 0.5 s for a whole reply", "size": "none"},
    "gradium": {"where": "hosted, GRADIUM_API_KEY", "price": "20,000 characters a month free, then $36-50 per 1M",
                "languages": "15 incl. de fr it", "latency": "~0.1 s to first audio (their figure)", "size": "none"},
    "elevenlabs": {"where": "hosted, ELEVENLABS_API_KEY", "price": "$40 per 1M characters (Flash v2.5)",
                   "languages": "32 incl. de fr it", "latency": "0.2 s to first audio (via OpenRouter)", "size": "none"},
}

GRADIUM_LANGS = frozenset({"en", "fr", "de", "es", "pt", "ar", "nl", "fi", "hi", "it", "ja", "ko", "no", "pl", "sv"})

_kokoro = None
_kokoro_lock = threading.Lock()

# ------------------------------------------------------------------ language


def norm_lang(code: str | None) -> str | None:
    """'de-CH' / 'de_DE' / 'German' → 'de'. None stays None."""
    if not code:
        return None
    c = code.strip().lower().replace("_", "-")
    names = {"german": "de", "deutsch": "de", "english": "en", "french": "fr", "français": "fr", "italian": "it",
             "italiano": "it", "spanish": "es", "portuguese": "pt"}
    if c in names:
        return names[c]
    c = c.split("-")[0]
    return {"nb": "nb", "no": "nb"}.get(c, c) if re.fullmatch(r"[a-z]{2,3}", c) else None


GERMAN = re.compile(r"[äöüÄÖÜ]|\b(ich|du|ist|nicht|und|der|die|das|ein|eine|habe|läuft|fertig|gemerkt|klicke|auf|mit|für|im)\b", re.I)


def is_german(text: str) -> bool:
    return len(GERMAN.findall(text)) >= 2 or bool(re.search(r"[äöüÄÖÜ]", text))


# Small words that mark French, Italian or Spanish (spacedive.lang only tells German from English).
_ROMANCE = {
    "fr": {"je", "j", "tu", "il", "elle", "nous", "vous", "le", "la", "les", "un", "une", "des", "du", "est", "et", "c", "ce",
           "l", "ai", "pas", "pour", "avec", "sur", "dans", "qui", "que", "oui", "voilà", "fichier", "ouvert", "fait"},
    "it": {"io", "il", "lo", "la", "gli", "le", "un", "una", "è", "e", "di", "del", "della", "che", "non", "per", "con", "ho",
           "ha", "sono", "l", "fatto", "aperto", "pronto", "salvato", "sì"},
    "es": {"yo", "el", "la", "los", "las", "un", "una", "es", "está", "y", "de", "del", "que", "no", "para", "con", "he",
           "ha", "lo", "listo", "abierto", "guardado", "sí", "hecho"},
}
_ROMANCE_WORD = re.compile(r"[a-zàâçéèêëîïôûùüÿñæœìòóúí]+", re.I)


def romance_of(text: str) -> str | None:
    """'fr', 'it' or 'es' when at least two small words clearly point to one of them, else None."""
    words = [w.lower() for w in _ROMANCE_WORD.findall(text)]
    scores = {code: sum(w in vocab for w in words) for code, vocab in _ROMANCE.items()}
    best = max(scores, key=scores.get)
    ranked = sorted(scores.values(), reverse=True)
    return best if ranked[0] >= 2 and ranked[0] > ranked[1] else None


def language_of(text: str, lang: str | None = None) -> str:
    """The language a reply is spoken in: the one given, else what the text looks like, else English.

    Text with no clear signal ("Opening Safari.", "Done.") is the fixed English wording in main.py, so it stays
    English. A third language set for the session (e.g. French) is used for such text too.
    """
    code = norm_lang(lang)
    if code:
        return code
    try:
        from spacedive import lang as jlang

        code = norm_lang(jlang.detect(text)) or romance_of(text)
        if code:
            return code
        cur = norm_lang(jlang.current())
        if cur and cur not in ("de", "en"):
            return cur
    except Exception:  # noqa: BLE001
        pass
    return "de" if is_german(text) else "en"


def spoken_lang(text: str, hint: str | None = None) -> str:
    """The language the voice uses for `text`. The text's own language when it clearly shows one; else the language
    of the words just heard when those were clear; else English. A passed or session language (`hint`) never makes
    an English reply German. `hint` only counts for a language other than German and English that the text does not
    contradict (a French session's short "Ouvert.")."""
    try:
        from spacedive import lang as jlang

        code = norm_lang(jlang.clear_lang(text)) or romance_of(text or "")
        if code:
            return code
        if is_german(text or ""):
            return "de"
        code = norm_lang(jlang.heard_clearly())
        if code:
            return code
    except Exception:  # noqa: BLE001
        pass
    code = norm_lang(hint)
    return code if code and code not in ("de", "en") else "en"


# ------------------------------------------------------------------ macOS say voices

_NOVELTY = {"Albert", "Bad News", "Bahh", "Bells", "Boing", "Bubbles", "Cellos", "Wobble", "Fred", "Good News", "Jester",
            "Junior", "Kathy", "Organ", "Superstar", "Ralph", "Trinoids", "Whisper", "Zarvox"}
_SAY_LINE = re.compile(r"^(?P<name>.+?)\s+(?P<loc>[a-z]{2,3}_[A-Za-z0-9]{2,4})\s+#")
# Usual good voices per language that ship with macOS (ranked after Premium/Enhanced downloads).
_SAY_PREFERRED = {"en": ("Daniel",), "de": ("Anna",), "fr": ("Thomas", "Jacques"), "it": ("Alice",), "es": ("Mónica",),
                  "pt": ("Joana", "Luciana"), "nl": ("Xander", "Ellen")}
# Preferred region per language (Swiss German first, then Germany; British English first).
_SAY_REGION = {"en": ("en_GB", "en_IE"), "de": ("de_CH", "de_DE"), "fr": ("fr_CH", "fr_FR"), "it": ("it_CH", "it_IT"),
               "es": ("es_ES",), "pt": ("pt_PT", "pt_BR")}


@lru_cache(maxsize=1)
def say_voices() -> tuple[tuple[str, str], ...]:
    """(name, locale) of every installed macOS voice."""
    try:
        out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return ()
    found = []
    for line in out.splitlines():
        m = _SAY_LINE.match(line)
        if m:
            found.append((m.group("name").strip(), m.group("loc")))
    return tuple(found)


def say_voice_for_lang(lang: str) -> str | None:
    """Best installed voice for a language: Premium > Enhanced > the usual one > any other. None when there is none."""
    env = os.environ.get(f"TTS_VOICE_{lang.upper()}") or (os.environ.get("TTS_VOICE") if lang == "en" else None)
    if env:
        return env
    regions = _SAY_REGION.get(lang, ())
    ranked = []
    for name, loc in say_voices():
        if not loc.lower().startswith(lang + "_") or name in _NOVELTY or "(" in name and "(Premium)" not in name and "(Enhanced)" not in name:
            continue
        preferred = _SAY_PREFERRED.get(lang, ())
        short = name.split(" (")[0]
        base = 0 if "(Premium)" in name else 2 if "(Enhanced)" in name else 4 if short in preferred else 6
        region = regions.index(loc) if loc in regions else len(regions)
        order = preferred.index(short) if short in preferred else len(preferred)
        ranked.append((base, region, order, name))
    return sorted(ranked)[0][3] if ranked else None


def best_say_voice() -> str:
    """English voice for `say` (kept for callers that print it)."""
    return say_voice_for_lang("en") or config.TTS_VOICE


def best_german_voice() -> str:
    return say_voice_for_lang("de") or "Anna"


def say_voice_for(text: str, lang: str | None = None) -> str:
    return say_voice_for_lang(language_of(text, lang)) or best_say_voice()


# ------------------------------------------------------------------ engine availability


def kokoro_available() -> bool:
    try:
        import kokoro_onnx  # noqa: F401
    except ImportError:
        return False
    return (KOKORO_DIR / KOKORO_MODEL).exists() and (KOKORO_DIR / KOKORO_VOICES_FILE).exists()


def piper_bin() -> str | None:
    for cand in (os.environ.get("PIPER_BIN"), str(PIPER_TOOLS / "bin" / "piper")):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return shutil.which("piper")


def piper_voice(lang: str) -> Path | None:
    name = os.environ.get(f"PIPER_VOICE_{lang.upper()}") or PIPER_BY_LANG.get(lang)
    if not name:
        return None
    p = Path(name) if name.endswith(".onnx") else PIPER_DIR / f"{name}.onnx"
    return p if p.exists() and Path(str(p) + ".json").exists() else None


def piper_languages() -> list[str]:
    langs = {lang for lang in PIPER_BY_LANG if piper_voice(lang)}
    langs |= {k[len("PIPER_VOICE_"):].lower() for k in os.environ if k.startswith("PIPER_VOICE_") and piper_voice(k[len("PIPER_VOICE_"):].lower())}
    return sorted(langs)


def piper_available() -> bool:
    return piper_bin() is not None and bool(piper_languages())


def openrouter_key() -> str:
    return os.environ.get("OPENROUTER_API_KEY", "")


def _local() -> bool:
    from spacedive import local

    return local.enabled()


def available(engine: str) -> tuple[bool, str]:
    """(usable now, reason in plain words)."""
    if engine == "say":
        return (shutil.which("say") is not None, "ready" if shutil.which("say") else "say not found (not a Mac?)")
    if engine in HOSTED and _local():
        return False, "off in local mode (replies stay on this Mac)"
    if engine == "kokoro":
        return (True, "ready") if kokoro_available() else (False, "not installed: spacedive voice install kokoro")
    if engine == "piper":
        if piper_bin() is None:
            return False, "not installed: spacedive voice install piper"
        langs = piper_languages()
        return (True, "ready: " + " ".join(langs)) if langs else (False, "no voice files: spacedive voice install piper")
    if engine == "openrouter":
        return (True, "ready (" + OPENROUTER_MODEL + ")") if openrouter_key() else (False, "needs OPENROUTER_API_KEY")
    if engine == "gradium":
        return (True, "ready") if GRADIUM_KEY else (False, "needs GRADIUM_API_KEY (free at gradium.ai)")
    if engine == "elevenlabs":
        if not ELEVEN_KEY:
            return False, "needs ELEVENLABS_API_KEY"
        return (True, "ready") if eleven_voice_ok() else (False, "ELEVENLABS_VOICE_ID is not a valid voice ID")
    return False, "unknown engine"


def supports(engine: str, lang: str) -> bool:
    """Can this engine speak this language well (native voice, not an accent)?"""
    if engine == "say":
        return True  # last resort: speaks every reply, with the language's voice when there is one
    if engine == "kokoro":
        return lang == "en" or lang in KOKORO_BY_LANG
    if engine == "piper":
        return piper_voice(lang) is not None
    if engine == "openrouter":
        voices = OPENROUTER_VOICES.get(OPENROUTER_MODEL)
        return voices is None or "*" in voices or lang in voices or bool(os.environ.get("SPACEDIVE_OPENROUTER_VOICE"))
    if engine == "elevenlabs":
        return True  # Flash v2.5 is multilingual
    if engine == "gradium":
        return lang in GRADIUM_LANGS
    return False


def configured() -> str:
    """The engine name the user set, or 'auto'."""
    for name in ("SPACEDIVE_TTS", "AUTODO_TTS", "SPACEDIVE_TTS", "TTS_ENGINE"):
        v = os.environ.get(name, "").strip().lower()
        if v in ENGINES or v == "auto":
            return v
    for name in ("SPACEDIVE_VOICE", "AUTODO_VOICE", "SPACEDIVE_VOICE"):  # these are on/off, but accept an engine name too
        v = os.environ.get(name, "").strip().lower()
        if v in ENGINES:
            return v
    return "auto"


def chain(engine: str | None = None) -> list[str]:
    """Engines to try for a reply, best first. Always ends with `say`."""
    e = (engine or configured()).strip().lower()
    local = _local()
    out: list[str] = []
    if e == "auto":
        if not local and ELEVEN_KEY:
            if eleven_voice_ok():
                out.append("elevenlabs")
            else:
                applog.warn("tts", "ELEVENLABS_VOICE_ID is not a valid voice ID; ElevenLabs is off")
        if not local and GRADIUM_KEY:  # 20,000 characters a month free
            out.append("gradium")
        if kokoro_available():
            out.append("kokoro")
        if piper_available():
            out.append("piper")
    elif e in ENGINES and e != "say":
        if e in HOSTED and local:
            pass  # local mode: the reply is made on this Mac
        elif available(e)[0]:
            out.append(e)
        else:
            print(f"  (tts: {e} {available(e)[1]}; using say)")
    out.append("say")
    return out


def _status(exc: BaseException | None) -> int | None:
    return getattr(getattr(exc, "response", None), "status_code", None)


def _refused(exc: BaseException | None) -> bool:
    """The hosted voice said no to the key or the account (401, 402, 403), or does not know the voice ID or model
    (404, 422): a setup error, trying again cannot help."""
    return _status(exc) in (401, 402, 403, 404, 422)


def _not_found(exc: BaseException | None) -> bool:
    return _status(exc) in (404, 422)


def _retryable(exc: BaseException | None) -> bool:
    """A short hiccup worth one more try: rate limit, server error, lost connection, empty audio. Never a setup
    error and never our own timeout."""
    code = _status(exc)
    if code is not None:
        return code == 429 or code >= 500
    if isinstance(exc, httpx.TimeoutException):
        return False
    return isinstance(exc, httpx.TransportError) or (isinstance(exc, ValueError) and "empty audio" in str(exc))


# Engines the user was already told about this session (one notice each, however many speakers).
_TOLD: set[str] = set()
_NAMES = {"elevenlabs": "ElevenLabs", "gradium": "Gradium", "openrouter": "OpenRouter", "kokoro": "Kokoro", "piper": "Piper"}


def _tell_user(engine: str, nxt: str, not_found: bool) -> None:
    """Say once on screen why the voice changed (a refused key or an unknown voice)."""
    if engine in _TOLD:
        return
    _TOLD.add(engine)
    try:
        from spacedive import lang
        from spacedive.pointer import buddy

        name = _NAMES.get(engine, engine)
        other = lang.t("die Mac-Stimme", "the Mac voice") if nxt == "say" else _NAMES.get(nxt, nxt)
        if not_found:
            text = lang.t("{name} kennt diese Stimme oder dieses Modell nicht, darum spricht {other}. "
                          "Prüf die Stimmen-ID in den Einstellungen.",
                          "{name} doesn't know that voice ID or model, so {other} speaks. Check the voice ID in Settings.",
                          name=name, other=other)
        else:
            text = lang.t("{name} hat den Schlüssel abgelehnt, darum spricht {other}. Prüf Einstellungen › Schlüssel.",
                          "{name} refused the key, so {other} speaks. Check Settings › Keys.", name=name, other=other)
        buddy.notice(text)
    except Exception as e:  # noqa: BLE001  (a missing buddy never breaks speech)
        applog.warn("tts", f"voice notice not shown: {e}")


def voices(key: str | None = None, client: httpx.Client | None = None) -> list[dict[str, str]]:
    """Every ElevenLabs voice the key can use, as [{"id", "name"}] sorted by name (GET /v2/voices, all pages).
    Empty without a key. Raises httpx errors so the caller can say what went wrong."""
    key = ELEVEN_KEY if key is None else key
    if not key:
        return []
    http = client or httpx.Client(timeout=httpx.Timeout(20.0))
    found: dict[str, str] = {}
    token, seen = None, set()
    try:
        while True:
            params = {"page_size": 100}
            if token:
                params["next_page_token"] = token
            r = http.get("https://api.elevenlabs.io/v2/voices", headers={"xi-api-key": key}, params=params)
            r.raise_for_status()
            data = r.json()
            for v in data.get("voices") or []:
                vid, name = v.get("voice_id"), v.get("name")
                if vid and eleven_voice_ok(vid):
                    found[vid] = name or vid
            token = data.get("next_page_token")
            if not data.get("has_more", bool(token)) or not token or token in seen:
                break
            seen.add(token)
    finally:
        if client is None:
            http.close()
    return sorted(({"id": k, "name": v} for k, v in found.items()), key=lambda d: (d["name"].lower(), d["id"]))


def pick(lang: str, engines: list[str]) -> str:
    return next(e for e in engines if supports(e, lang))


# ------------------------------------------------------------------ synthesis (to a file, no playback)


def kokoro_model():
    global _kokoro
    with _kokoro_lock:
        if _kokoro is None:
            from kokoro_onnx import Kokoro

            _kokoro = Kokoro(str(KOKORO_DIR / KOKORO_MODEL), str(KOKORO_DIR / KOKORO_VOICES_FILE))
        return _kokoro


def kokoro_voice(lang: str) -> tuple[str, str]:
    """(espeak language, voice) for Kokoro."""
    if lang == "en":
        v = KOKORO_VOICE
        return ("en-gb" if v.startswith("b") else "en-us"), v
    espeak, voice = KOKORO_BY_LANG[lang]
    return espeak, os.environ.get(f"KOKORO_VOICE_{lang.upper()}", voice)


def kokoro_synthesize(text: str, path: Path, speed: float = KOKORO_SPEED, lang: str = "en") -> Path | None:
    """Kokoro-82M (Apache-2.0) on CPU: about 5x faster than real time on Apple Silicon, nothing leaves the Mac."""
    try:
        import soundfile as sf

        espeak, voice = kokoro_voice(lang)
        k = kokoro_model()
        with _kokoro_lock:
            samples, rate = k.create(text, voice=voice, speed=speed, lang=espeak)
        tmp = path.with_suffix(".part.wav")
        sf.write(str(tmp), samples, rate)
        tmp.replace(path)
        return path
    except Exception as e:  # noqa: BLE001
        print(f"  (tts: kokoro failed, using say: {e})")
        return None


def piper_synthesize(text: str, path: Path, lang: str) -> Path | None:
    exe, model = piper_bin(), piper_voice(lang)
    if not exe or not model:
        return None
    tmp = path.with_suffix(".part.wav")
    try:
        r = subprocess.run([exe, "-m", str(model), "-f", str(tmp), "--", text], capture_output=True, text=True, timeout=20)
        if r.returncode or not tmp.exists() or tmp.stat().st_size == 0:
            print(f"  (tts: piper failed, using say: {(r.stderr or '').strip()[-200:]})")
            return None
        tmp.replace(path)
        return path
    except Exception as e:  # noqa: BLE001
        print(f"  (tts: piper failed, using say: {e})")
        return None


def say_synthesize(text: str, path: Path, voice: str, rate: int) -> Path | None:
    try:
        subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", str(path), text], check=True, capture_output=True, timeout=30)
        return path if path.exists() and path.stat().st_size > 0 else None
    except Exception as e:  # noqa: BLE001
        print(f"  (tts: say failed: {e})")
        return None


# ------------------------------------------------------------------ speaker


def _plain(text: str) -> str:
    """Lower case, letters and digits only, single spaces (to compare what was heard with what was said)."""
    return " ".join(re.sub(r"[^\w]+", " ", (text or "").lower()).replace("_", " ").split())

# A hosted voice gets this long (connect + whole sentence) before the next engine speaks that sentence.
CLOUD_TIMEOUT = float(os.environ.get("SPACEDIVE_TTS_TIMEOUT", "8.0"))
# One slow or failed sentence never turns the hosted voice off: the next sentence tries it again. After
# CLOUD_STRIKES failures in a row it rests for CLOUD_REST_S, then is tried again. Only a refused key or an
# empty account (HTTP 401, 402, 403) turns it off for the session: every try would fail the same way.
CLOUD_STRIKES = int(os.environ.get("SPACEDIVE_TTS_STRIKES", "2"))
CLOUD_REST_S = float(os.environ.get("SPACEDIVE_TTS_REST", "60"))
# How long the player waits for the next sentence (the reply may still be being written).
NEXT_SENTENCE_WAIT = float(os.environ.get("SPACEDIVE_TTS_NEXT_WAIT", "30"))
_END = object()


def _limits() -> httpx.Limits:
    """Keep the voice connection open between replies (httpx closes an idle one after 5 s: a new TLS handshake
    before every answer)."""
    try:
        from spacedive.brain import warm

        return warm.limits()
    except Exception:  # noqa: BLE001
        return httpx.Limits(keepalive_expiry=30.0)


@dataclass
class Clip:
    """One sentence ready to play: a file (afplay), live text for `say`, or audio still arriving (`live`)."""

    engine: str
    path: Path | None
    voice: str
    text: str
    live: "PcmPlayback | None" = None


STREAM_RATE = 24000  # half of the usual 48 kHz output: a clean 1:2 resample, and offered on every ElevenLabs plan
# `say` gets straight quotes: "Facebook’s" is read as a word, never as a stray symbol.
_SAY_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def stream_enabled() -> bool:
    """Play ElevenLabs audio while it downloads (SPACEDIVE_TTS_STREAM=off: wait for the whole sentence)."""
    if (os.environ.get("SPACEDIVE_TTS_STREAM") or "on").strip().lower() in ("0", "off", "no", "false"):
        return False
    try:
        import sounddevice  # noqa: F401
    except Exception:  # noqa: BLE001  (no audio output library: the file path as before)
        return False
    return True


class PcmPlayback:
    """One sentence played while its raw 16-bit mono audio still arrives. Looks like a Popen to the speaker: poll(),
    terminate(), wait(). The download runs from the start (buffered); the sound starts with start().

    Clean sound rules: only whole samples ever leave the buffer (a lone odd byte would shift every later sample and
    turn the voice into static); playback waits for PREBUFFER seconds of audio first; when the download falls behind
    it pauses (a short fade, then silence) and resumes only once REBUFFER seconds are back, never a dribble of
    clicks; a barge-in fades out over a few ms instead of a hard cut; the stream is closed when done."""

    PREBUFFER = 0.20  # seconds of audio held before the first sound
    REBUFFER = 0.12  # seconds needed to resume after the download fell behind
    FADE = 0.006  # seconds: the ramp at a pause, a resume and a barge-in (no click)
    LATENCY = 0.06  # seconds of device buffer: room for a busy Python thread without a dropout

    def __init__(self, chunks: Iterator[bytes], first: bytes, close=None, rate: int = STREAM_RATE,  # noqa: ANN001
                 output=None) -> None:  # noqa: ANN001
        self.rate = rate
        self._buf = bytearray(first)
        self._lock = threading.Lock()
        self._loaded = threading.Event()
        self._finished = threading.Event()
        self._close = close
        self._stopped = False
        self._stopping = False  # terminate(): fade out at the next callback, then stop
        self._primed = False  # enough audio arrived to start (or resume) sounding
        self._fade_in = True  # the next sound after a pause starts with a short ramp
        self._stream = None
        self._output = output  # tests pass a fake sounddevice module
        self.underruns = 0  # pauses because the download fell behind (logged at the end)
        self.pid = None  # a Popen field some callers print

        def load() -> None:
            try:
                for ch in chunks:
                    if self._stopped:
                        break
                    if ch:
                        with self._lock:
                            self._buf += ch
            except Exception as e:  # noqa: BLE001  (what arrived still plays)
                applog.error("tts", "streamed audio broke off", e)
            finally:
                self._loaded.set()
                if close is not None:
                    try:
                        close()
                    except Exception:  # noqa: BLE001
                        pass

        threading.Thread(target=load, daemon=True, name="tts-stream-load").start()

    def _bytes(self, seconds: float) -> int:
        return int(self.rate * seconds) * 2

    def _ramp(self, chunk: bytes, up: bool) -> bytes:
        """The first (up) or last (down) FADE seconds of whole samples, scaled linearly; the rest untouched."""
        k = min(len(chunk) // 2, int(self.rate * self.FADE))
        if k <= 0:
            return chunk
        a = array.array("h")
        a.frombytes(chunk)
        if sys.byteorder != "little":
            a.byteswap()
        n = len(a)
        for i in range(k):
            g = (i + 1) / (k + 1)
            j = i if up else n - 1 - i
            a[j] = int(a[j] * g)
        if sys.byteorder != "little":
            a.byteswap()
        return a.tobytes()

    def _fill(self, outdata, frames, _time, _status) -> None:  # noqa: ANN001
        n = len(outdata)  # bytes: frames x 1 channel x 2 bytes (RawOutputStream hands a raw byte buffer)
        n -= n % 2
        stop = False
        with self._lock:
            have = len(self._buf) - len(self._buf) % 2  # whole samples only, ever
            done = self._loaded.is_set()
            if self._stopping:
                take = min(have, self._bytes(self.FADE))
                chunk = self._ramp(bytes(self._buf[:take]), up=False) if take else b""
                self._buf.clear()
                stop = True
            else:
                if not self._primed and (have >= self._bytes(self.PREBUFFER if self._fade_in and not self.underruns
                                                             else self.REBUFFER) or done):
                    self._primed = True
                if not self._primed:
                    chunk = b""
                else:
                    take = min(have, n)
                    chunk = bytes(self._buf[:take])
                    del self._buf[:take]
                    if self._fade_in and chunk:
                        chunk = self._ramp(chunk, up=True) if self.underruns else chunk
                        self._fade_in = False
                    if take < n:
                        if done:
                            stop = True  # the end: what is left plays, then the stream stops
                        else:  # the download fell behind: fade what we have, then wait for REBUFFER
                            if chunk:
                                chunk = self._ramp(chunk, up=False)
                            self._primed = False
                            self._fade_in = True
                            self.underruns += 1
        outdata[:len(chunk)] = chunk
        if len(chunk) < len(outdata):
            outdata[len(chunk):] = b"\x00" * (len(outdata) - len(chunk))
        if stop:
            raise (self._output or _sd()).CallbackStop

    def _done(self) -> None:
        self._finished.set()
        st = self._stream
        if st is not None:  # never close from inside PortAudio's own callback thread
            def shut() -> None:
                try:
                    st.close()
                except Exception:  # noqa: BLE001
                    pass
            threading.Thread(target=shut, daemon=True, name="tts-stream-close").start()
        if self.underruns:
            applog.info("tts", f"streamed audio paused {self.underruns}x for the download")

    def start(self) -> "PcmPlayback":
        sd = self._output or _sd()
        self._stream = sd.RawOutputStream(samplerate=self.rate, channels=1, dtype="int16", callback=self._fill,
                                          finished_callback=self._done, latency=self.LATENCY)
        self._stream.start()
        return self

    def poll(self) -> int | None:
        return 0 if self._finished.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        self._finished.wait(timeout)
        return 0

    def terminate(self) -> None:
        """Stop now: the download ends, the sound fades out over a few ms (no pop), poll() is 0 at once."""
        self._stopped = True
        self._stopping = True
        st = self._stream
        if st is None:
            self._finished.set()
            return
        self._finished.set()

        def guard() -> None:  # a stream that never calls back again (device gone) is aborted
            time.sleep(0.25)
            try:
                if st.active:
                    st.abort()
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=guard, daemon=True, name="tts-stream-stop").start()

    kill = terminate


def _sd():  # noqa: ANN202
    import sounddevice

    return sounddevice


class Speaker:
    def __init__(self, enabled: bool = True, engine: str | None = None) -> None:
        self.enabled = enabled
        self.engines = chain(engine)
        self.engine = self.engines[0]
        self.voice = self.voice_for(self.engine, "en")
        self.rate = config.TTS_RATE
        self.proc: subprocess.Popen | None = None
        self.last_engine = self.engine
        self.http = httpx.Client(timeout=httpx.Timeout(CLOUD_TIMEOUT), limits=_limits())
        if self.enabled and "elevenlabs" in self.engines:  # the voice host is warmed with the model hosts on key down
            try:
                from spacedive.brain import warm

                warm.register(self.http, "https://api.elevenlabs.io")
            except Exception:  # noqa: BLE001
                pass
        self.failed: set[str] = set()  # hosted engines whose key was refused (401/402/403): off for this session
        self.first_sound_s: float | None = None  # reply → first sound started, last reply (seconds)
        self._errors: dict[str, BaseException] = {}
        self._gen = 0  # bumped by interrupt(): a running reply stops at its next step
        self._pipe: threading.Thread | None = None
        self._pipe_gen = -1
        self._lock = threading.Lock()
        self.level_sink = None  # optional callback(0..1): the reply's level while it plays (buddy), ~30 Hz
        self.on_idle = None  # optional callback(): a reply finished playing on its own (not interrupted)
        self.last_spoken = ""  # what the last reply said, as spoken (for is_echo)
        self.spoke_until = 0.0  # time.monotonic() when the last reply stopped sounding
        self._making: dict[int, int] = {}  # generation → replies whose first sentence is still being made
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if self.enabled and self.engine in HOSTED:
            threading.Thread(target=self._prewarm, daemon=True).start()
        if self.enabled and "kokoro" in self.engines:
            threading.Thread(target=self._warm_kokoro, daemon=True).start()

    # ------------------------------------------------------------ public

    def say(self, text: str, wait: bool = False, lang: str | None = None, kind: str = "answer") -> float:
        """Speak asynchronously in the reply's language. Returns an estimated duration in seconds, 0.0 when silent.

        kind: answer | fail | ask | action | chatter; spacedive.voice.talk decides what is spoken. A reply that would go to
        a basic (robotic) macOS voice stays silent unless SPACEDIVE_TALK=all: the caption shows it instead.
        The text is cleaned for the ear first (no markdown, links, emoji, code or long IDs; units spelled out), then
        spoken sentence by sentence: the first sentence plays while the next ones are made.
        """
        from spacedive.voice import talk

        if not text or not self.enabled or not talk.allowed(kind):
            return 0.0
        start = self._gen  # an interrupt() while the first sentence is being made cancels this reply
        code = spoken_lang(text, lang)  # the reply's own language picks the voice, never only the session's
        spoken = speech_text.clean(text, code)
        if not spoken:
            return 0.0
        parts = speech_text.sentences(spoken)
        return self._speak(parts[0], parts[1:], code, wait, whole=spoken, start=start)

    speak = say

    def say_stream(self, deltas: Iterable[str], wait: bool = False, lang: str | None = None, kind: str = "answer") -> float:
        """Speak a reply that is still being written (model tokens): the first sentence starts as soon as it is
        complete, the rest follows as it arrives. Returns the estimated length of the first sentence, 0.0 when silent."""
        from spacedive.voice import talk

        if not self.enabled or not talk.allowed(kind):
            return 0.0
        start = self._gen
        it = iter(deltas)
        raw = ""
        for d in it:  # read until the first sentence is complete (its language decides the voice)
            raw += d or ""
            if speech_text._split(raw.replace("```", "") if raw.count("```") % 2 == 0 else "")[0]:
                break
        st = speech_text.SentenceStream(spoken_lang(raw, lang) if raw.strip() else (norm_lang(lang) or "en"))
        first = st.feed(raw)
        while not first:  # the first sentence cleaned to nothing ("👍.", a code block): read on, never drop the rest
            d = next(it, None)
            if d is None:
                break
            first = st.feed(d)

        def rest() -> Iterator[str]:
            yield from first[1:]
            for d in it:
                yield from st.feed(d)
            yield from st.close()

        if not first:
            first = st.close()
            if not first:
                return 0.0
            return self._speak(first[0], first[1:], st.lang, wait, whole=None, start=start)
        return self._speak(first[0], rest(), st.lang, wait, whole=None, start=start)

    def render(self, text: str, lang: str, to_file: bool = False, skip: tuple[str, ...] = ()) -> tuple[str, Path | None]:
        """Make the audio for one sentence. Returns (engine used, file) — file None means "speak live with say".

        A hosted engine that times out (CLOUD_TIMEOUT) or fails leaves this sentence to the next engine and is tried
        again on the next one (see mark_failed). to_file=True also renders `say` to a file (`spacedive voice test --out`).
        """
        for engine in self.engines:
            if engine in skip or self.resting(engine) or not supports(engine, lang):
                continue
            if engine == "say":
                if not to_file:
                    return "say", None
                p = self._key(text, "say", lang).with_suffix(".aiff")
                return "say", say_synthesize(text, p, self.voice_for("say", lang), self.rate)
            p = self._cached(text, engine, lang)
            if p is None:
                p = self._synth_bounded(text, engine, lang)
            if p is not None:
                return engine, p
        return "say", None

    @property
    def _play_lock(self) -> threading.Lock:
        """Guards (generation, current process): interrupt() and starting a sentence never interleave."""
        lk = self.__dict__.get("_play_lock_")
        return lk if lk is not None else self.__dict__.setdefault("_play_lock_", threading.Lock())

    def interrupt(self) -> None:
        with self._play_lock:
            self._gen += 1
            proc = self.proc
        if proc and proc.poll() is None:
            proc.terminate()
            self.spoke_until = time.monotonic()

    def speaking(self) -> bool:
        """True while a reply plays, and already while its first sentence is being made (so Stop works then too)."""
        if self.proc and self.proc.poll() is None:
            return True
        if self.__dict__.get("_making", {}).get(self._gen):
            return True
        return bool(self._pipe and self._pipe.is_alive() and self._pipe_gen == self._gen)

    def is_echo(self, text: str, now: float | None = None) -> bool:
        """Did the mic just hear our own voice? True while speaking, within 1.5 s after, or when the heard text is the
        last reply (or a part of it of 12+ characters)."""
        if self.speaking():
            return True
        now = time.monotonic() if now is None else now
        if self.spoke_until and now - self.spoke_until < 1.5:
            return True
        heard, said = _plain(text), _plain(self.last_spoken)
        if not heard or not said:
            return False
        return heard == said or (len(heard) >= 12 and heard in said)

    def voice_for(self, engine: str, lang: str) -> str:
        if engine == "say":
            return say_voice_for_lang(lang) or best_say_voice()
        if engine == "kokoro":
            return kokoro_voice(lang)[1] if supports("kokoro", lang) else KOKORO_VOICE
        if engine == "piper":
            v = piper_voice(lang)
            return v.stem if v else ""
        if engine == "openrouter":
            if os.environ.get("SPACEDIVE_OPENROUTER_VOICE"):
                return os.environ["SPACEDIVE_OPENROUTER_VOICE"]
            voices = OPENROUTER_VOICES.get(OPENROUTER_MODEL, {})
            return voices.get(lang) or voices.get("*") or voices.get("en", "")
        if engine == "elevenlabs":
            return ELEVEN_VOICE
        if engine == "gradium":
            return os.environ.get(f"GRADIUM_VOICE_{lang.upper()}", "") or GRADIUM_VOICE
        return ""

    # ------------------------------------------------------------ sentence pipeline

    def clip(self, text: str, lang: str) -> Clip | None:
        """One sentence ready to play, or None when only a robotic voice is left (the caption shows it)."""
        from spacedive.voice import talk

        live = self._stream_first(text, lang)
        if isinstance(live, PcmPlayback):
            return Clip("elevenlabs", None, "", text, live=live)
        # A streamed try that failed or timed out was counted already: this sentence goes to the next voice at once.
        engine, path = self.render(text, lang, skip=("elevenlabs",)) if live == "failed" else self.render(text, lang)
        if path is not None:
            return Clip(engine, path, "", text)
        voice = say_voice_for(text, lang)
        if talk.mode() != "all" and not talk.say_voice_ok(voice):
            return None
        return Clip("say", None, voice, text)

    def _stream_first(self, text: str, lang: str) -> "PcmPlayback | str | None":
        """ElevenLabs audio that starts playing at its first bytes (~190 ms) instead of the whole sentence (~270 ms
        plus afplay). Only when ElevenLabs is the voice for this sentence and it is not cached. None: not tried, the
        file path as before. "failed": tried, no first bytes within CLOUD_TIMEOUT or an error (counted like a failed
        sentence), so the next voice speaks this one without a second wait."""
        engine = next((e for e in getattr(self, "engines", ()) if not self.resting(e) and supports(e, lang)), None)
        if engine != "elevenlabs" or not ELEVEN_KEY or _local() or self._cached(text, engine, lang) is not None \
                or not stream_enabled():
            return None
        body = {"text": text, "model_id": ELEVEN_MODEL,
                "voice_settings": {"stability": 0.5, "similarity_boost": 0.8, "speed": float(ELEVEN_SPEED)}}
        if "v2_5" in ELEVEN_MODEL:
            body["language_code"] = lang
        box: list = []
        gave_up = threading.Event()

        def opening() -> None:
            cm = None
            try:
                cm = self.http.stream("POST", f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVEN_VOICE}/stream",
                                      headers={"xi-api-key": ELEVEN_KEY}, json=body,
                                      params={"output_format": f"pcm_{STREAM_RATE}"})
                r = cm.__enter__()
                if r.status_code >= 400:
                    r.read()
                    r.raise_for_status()
                it = r.iter_bytes()
                first = next((ch for ch in it if ch), b"")
                if not first or gave_up.is_set():
                    cm.__exit__(None, None, None)
                    box.append(None)
                    return
                box.append(PcmPlayback(it, first, close=lambda: cm.__exit__(None, None, None)))
            except Exception as e:  # noqa: BLE001  (counted below; the next voice speaks this sentence)
                if cm is not None:
                    try:
                        cm.__exit__(None, None, None)
                    except Exception:  # noqa: BLE001
                        pass
                box.append(e)

        t = threading.Thread(target=opening, daemon=True, name="tts-stream-open")
        t.start()
        t.join(CLOUD_TIMEOUT + 0.25)
        if t.is_alive() or not box:
            gave_up.set()
            for late in box:  # arrived between the wait and now: it never plays
                if isinstance(late, PcmPlayback):
                    late.terminate()
            self.mark_failed("elevenlabs", f"timed out after {CLOUD_TIMEOUT:g} s",
                             TimeoutError(f"no audio within {CLOUD_TIMEOUT:g} s"))
            return "failed"
        got = box[0]
        if isinstance(got, Exception):
            print(f"  (tts: streamed audio failed: {applog.redact(str(got))[:160]})")
            self.mark_failed("elevenlabs", "failed", got)
            return "failed"
        if got is None:
            return None  # no audio in the answer: the file path tries once more
        self._strikes()["elevenlabs"] = 0
        return got

    def _play(self, c: Clip, gen: int | None = None) -> bool:
        """Start one sentence. With `gen`: only if no interrupt() came since (checked and started under one lock,
        so a barge-in can never slip between the check and the new afplay/say). False when it did not start."""
        with self._play_lock:
            if gen is not None and gen != self._gen:
                if c.live is not None:
                    c.live.terminate()  # stopped before it played: the download ends too
                return False
            if c.live is not None:
                proc = c.live.start()
            elif c.path is not None:
                proc = subprocess.Popen(["afplay", str(c.path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                # Never an empty voice name: that is the system voice, whatever its language. Straight quotes only.
                voice = c.voice or say_voice_for_lang(spoken_lang(c.text)) or best_say_voice()
                text = c.text.translate(_SAY_QUOTES)
                proc = subprocess.Popen(["say", "-v", voice, "-r", str(self.rate), text],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.proc = proc
        from spacedive.voice import turn_timing

        turn_timing.first_sound()
        self.last_engine = c.engine
        if self.level_sink is not None:  # the buddy moves with each sentence while it plays
            from spacedive.pointer.level import follow_playback

            follow_playback(proc, c.path, self.level_sink)
        return True

    def _speak(self, first: str, rest: list[str] | Iterator[str], lang: str, wait: bool, whole: str | None,
               start: int | None = None) -> float:
        t0 = time.perf_counter()
        mark = self._gen if start is None else start
        making = self.__dict__.setdefault("_making", {})
        with self._lock:
            making[mark] = making.get(mark, 0) + 1
        try:
            c = self.clip(first, lang)
        finally:
            with self._lock:
                making[mark] -= 1
                if making[mark] <= 0:
                    making.pop(mark, None)
        if c is None:
            return 0.0  # never a robotic voice: the caller shows the caption and plays the chime
        with self._play_lock:
            if start is not None and self._gen != start:
                return 0.0  # interrupted (barge-in, talk key) while the first sentence was being made: stay quiet
            self._gen += 1  # stop the previous reply
            gen, old = self._gen, self.proc
        if old is not None and old.poll() is None:
            old.terminate()
        if c.engine == "say" and c.live is None and c.path is None and whole is not None:
            c = Clip("say", None, c.voice, whole)  # `say` speaks as it goes: one process for the whole reply
            rest = []
        if c.engine == "say" and any(e != "say" for e in self.engines):
            why = ", ".join(f"{e} {'off' if e in self.failed else 'resting'}" for e in self.engines
                            if e != "say" and self.resting(e)) or "no other voice for this language"
            applog.warn("tts", f"the Mac voice speaks this reply ({why})")
        if not self._play(c, gen):
            return 0.0
        self.last_spoken = c.text
        self.first_sound_s = time.perf_counter() - t0
        applog.info("tts", f"first sound after {self.first_sound_s:.2f} s ({c.engine})")
        est = 0.25 + len((whole or first).split()) * 60.0 / self.rate
        if not isinstance(rest, list) or rest:
            self._pipe_gen = gen
            self._pipe = threading.Thread(target=self._pipeline, args=(gen, iter(rest), lang), daemon=True,
                                          name="tts-pipeline")
            self._pipe.start()
        threading.Thread(target=self._watch_idle, args=(gen,), daemon=True, name="tts-idle").start()
        if wait:
            if self._pipe is not None and self._pipe_gen == gen:
                self._pipe.join()
            if self.proc is not None and self._gen == gen:
                self.proc.wait()
        return est

    def _pipeline(self, gen: int, rest: Iterator[str], lang: str) -> None:
        """Make the next sentences while the current one plays; play each as soon as the previous one ends."""
        q: queue.Queue = queue.Queue()

        def make() -> None:
            try:
                for s in rest:
                    if self._gen != gen:
                        break
                    q.put(self.clip(s, lang))
            except Exception as e:  # noqa: BLE001  (a broken token stream must not leave the player waiting)
                applog.error("tts", "reply stream broke off", e)
            q.put(_END)

        threading.Thread(target=make, daemon=True, name="tts-make").start()
        while True:
            try:
                nxt = q.get(timeout=NEXT_SENTENCE_WAIT)
            except queue.Empty:
                applog.warn("tts", f"next sentence not ready after {NEXT_SENTENCE_WAIT:g} s; stopped")
                return
            if nxt is _END or self._gen != gen:
                return
            if nxt is None:
                continue
            self._wait_playing(gen)
            if not self._play(nxt, gen):
                return
            self.last_spoken = (self.last_spoken + " " + nxt.text).strip()

    def _watch_idle(self, gen: int) -> None:
        """When reply `gen` ends on its own: note the time (is_echo) and call on_idle (the caption may go)."""
        while self._gen == gen and ((self._pipe is not None and self._pipe_gen == gen and self._pipe.is_alive())
                                    or (self.proc is not None and self.proc.poll() is None)):
            time.sleep(0.05)
        if self._gen != gen:
            return
        self.spoke_until = time.monotonic()
        cb = self.__dict__.get("on_idle")
        if cb is not None:
            try:
                cb()
            except Exception as e:  # noqa: BLE001
                applog.warn("tts", f"on_idle failed: {e}")

    def _wait_playing(self, gen: int) -> None:
        while self.proc is not None and self.proc.poll() is None and self._gen == gen:
            time.sleep(0.02)

    # ------------------------------------------------------------ cache / synth

    def _key(self, text: str, engine: str | None = None, lang: str = "en") -> Path:
        engine = engine or self.engine
        model = {"elevenlabs": ELEVEN_MODEL, "openrouter": OPENROUTER_MODEL}.get(engine, "")
        speed = {"elevenlabs": ELEVEN_SPEED, "kokoro": str(KOKORO_SPEED)}.get(engine, "")
        h = hashlib.sha1(f"{engine}|{self.voice_for(engine, lang)}|{lang}|{model}|{speed}|{text}".encode()).hexdigest()[:20]
        ext = ".wav" if engine in ("kokoro", "piper", "gradium") else ".mp3"
        return CACHE_DIR / f"{h}{ext}"

    def _cached(self, text: str, engine: str | None = None, lang: str = "en") -> Path | None:
        p = self._key(text, engine, lang)
        return p if p.exists() and p.stat().st_size > 0 else None

    def _synth_bounded(self, text: str, engine: str, lang: str) -> Path | None:
        """Synthesize; a hosted engine runs in its own thread with a hard CLOUD_TIMEOUT (DNS hangs included).
        On a timeout or an error the failure is counted (mark_failed). Never hangs."""
        if engine not in HOSTED:
            return self._synthesize(text, engine, lang)
        box: list[Path | None] = []

        def attempt() -> None:
            t0 = time.monotonic()
            p = self._synthesize(text, engine, lang)
            if p is None and _retryable(self._errors.get(engine)) and time.monotonic() - t0 < CLOUD_TIMEOUT / 2:
                time.sleep(0.25)  # a short hiccup: one more try before the next engine takes the sentence
                self._errors.pop(engine, None)
                p = self._synthesize(text, engine, lang)
            box.append(p)

        t = threading.Thread(target=attempt, daemon=True, name=f"tts-{engine}")
        t.start()
        t.join(CLOUD_TIMEOUT + 0.25)
        if t.is_alive():
            self.mark_failed(engine, f"timed out after {CLOUD_TIMEOUT:g} s",
                             TimeoutError(f"no audio within {CLOUD_TIMEOUT:g} s"))
            return None
        p = box[0] if box else None
        if p is None:
            self.mark_failed(engine, "failed", self._errors.pop(engine, None))
        else:
            self._strikes()[engine] = 0
        return p

    def _strikes(self) -> dict[str, int]:
        return self.__dict__.setdefault("_strike_count", {})

    def _rests(self) -> dict[str, float]:
        return self.__dict__.setdefault("_rest_until", {})

    def resting(self, engine: str) -> bool:
        """Skipped for now: turned off for the session (key refused), or resting after failures in a row."""
        return engine in self.failed or self._rests().get(engine, 0.0) > time.monotonic()

    def mark_failed(self, engine: str, why: str, exc: BaseException | None = None) -> None:
        """A hosted engine failed one sentence; the next engine speaks it. A refused key or empty account (HTTP 401,
        402, 403) turns the engine off for the session; CLOUD_STRIKES failures in a row rest it for CLOUD_REST_S."""
        refused = _refused(exc)
        with self._lock:
            if engine in self.failed:
                return
            newly_off = refused
            n = self._strikes()[engine] = self._strikes().get(engine, 0) + 1
            if refused:
                self.failed.add(engine)
            elif n >= CLOUD_STRIKES:
                self._rests()[engine] = time.monotonic() + CLOUD_REST_S
                self._strikes()[engine] = 0
        nxt = next((e for e in self.engines if e != engine and not self.resting(e)), "say")
        if refused and _not_found(exc):
            line = f"{engine} {why} (voice ID or model not found); using {nxt} for this session"
        elif refused:
            line = f"{engine} {why} (key refused or no credit); using {nxt} for this session"
        elif engine in self._rests() and self._rests()[engine] > time.monotonic():
            line = f"{engine} {why} {n} times in a row; using {nxt} for {CLOUD_REST_S:g} s, then {engine} again"
        else:
            line = f"{engine} {why}; {nxt} speaks this sentence, {engine} the next"
        applog.error("tts", line, exc)
        print(f"  (tts: {line})")
        if newly_off:
            _tell_user(engine, nxt, _not_found(exc))

    def _synthesize(self, text: str, engine: str | None = None, lang: str = "en") -> Path | None:
        engine = engine or self.engine
        p = self._key(text, engine, lang)
        if engine == "kokoro":
            return kokoro_synthesize(text, p, lang=lang)
        if engine == "piper":
            return piper_synthesize(text, p, lang)
        if engine == "openrouter":
            return self._http_audio(p, OPENROUTER_URL, {"Authorization": f"Bearer {openrouter_key()}"},
                                    {"model": OPENROUTER_MODEL, "input": text, "voice": self.voice_for("openrouter", lang),
                                     "response_format": "mp3"}, None, "openrouter")
        if engine == "gradium":
            return self._http_audio(p, GRADIUM_URL, {"x-api-key": GRADIUM_KEY},
                                    {"text": text, "voice_id": self.voice_for("gradium", lang), "output_format": "wav",
                                     "only_audio": True}, None, "gradium")
        if engine == "elevenlabs":
            body = {"text": text, "model_id": ELEVEN_MODEL,
                    "voice_settings": {"stability": 0.5, "similarity_boost": 0.8, "speed": float(ELEVEN_SPEED)}}
            if "v2_5" in ELEVEN_MODEL:
                body["language_code"] = lang  # Flash/Turbo v2.5 take a language hint
            # Streaming endpoint: bytes arrive while Flash is still making them, so a short sentence is complete
            # soon after the first byte.
            return self._http_audio(p, f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVEN_VOICE}/stream",
                                    {"xi-api-key": ELEVEN_KEY}, body, {"output_format": "mp3_22050_32"}, "elevenlabs",
                                    stream=True)
        return None

    def _http_audio(self, p: Path, url: str, headers: dict, body: dict, params: dict | None, name: str,
                    stream: bool = False) -> Path | None:
        if _local():
            return None  # never reached through chain(); a second lock on the door
        tmp = p.with_suffix(".part")
        deadline = time.monotonic() + CLOUD_TIMEOUT
        try:
            if stream:
                with self.http.stream("POST", url, headers=headers, params=params, json=body) as r:
                    r.raise_for_status()
                    with tmp.open("wb") as f:
                        for chunk in r.iter_bytes():
                            f.write(chunk)
                            if time.monotonic() > deadline:
                                raise TimeoutError(f"audio not complete within {CLOUD_TIMEOUT:g} s")
                if tmp.stat().st_size == 0:
                    raise ValueError("empty audio")
            else:
                r = self.http.post(url, headers=headers, params=params, json=body)
                r.raise_for_status()
                if not r.content:
                    raise ValueError("empty audio")
                tmp.write_bytes(r.content)
            tmp.replace(p)
            return p
        except Exception as e:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            self._errors[name] = e
            print(f"  (tts: {name} failed: {applog.redact(str(e))[:160]})")
            return None

    def _prewarm(self) -> None:
        """Cache the common phrases. Stops at the first failure (a reply marks the engine failed, not the warm-up)."""
        for phrase in PREWARM:
            if self.engine in self.failed:
                return
            if self._cached(phrase, self.engine, "en") is None and self._synthesize(phrase, self.engine, "en") is None:
                self._errors.pop(self.engine, None)
                return

    def _warm_kokoro(self) -> None:
        """Load the model and run one tiny synthesis, so the first real reply is not the slow one (~0.9 s → ~0.4 s)."""
        try:
            k = kokoro_model()
            with _kokoro_lock:
                k.create("Ready.", voice=kokoro_voice("en")[1], speed=KOKORO_SPEED, lang=kokoro_voice("en")[0])
        except Exception:  # noqa: BLE001
            pass


_default: Speaker | None = None


def set_default(speaker: Speaker | None) -> None:
    """Use this speaker for every tts.speak() (guide steps, suggestions): one voice, so Esc, Stop and the talk key
    hush them all, and a new line replaces the one before instead of talking over it."""
    global _default
    _default = speaker


def default() -> Speaker:
    global _default
    if _default is None:
        _default = Speaker()
    return _default


def speak(text: str, lang: str | None = None, wait: bool = False, kind: str = "answer") -> float:
    """Say `text` in `lang` (or the language it is written in) on the shared speaker (set_default)."""
    return default().say(text, wait=wait, lang=lang, kind=kind)


def timed_render(speaker: Speaker, text: str, lang: str) -> tuple[str, Path | None, float]:
    """(engine, file, seconds) for one reply rendered to a file. Used by `spacedive voice test`."""
    t0 = time.perf_counter()
    engine, path = speaker.render(text, lang, to_file=True)
    return engine, path, time.perf_counter() - t0
