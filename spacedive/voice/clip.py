"""Hold to talk, whole clip: everything said during one hold is turned into text when the key goes up.

Apple's live text lags the voice and cuts at pauses ("Go to my Link" for "go to linkedin.com/in/…"), so the words
that start a task come from a strong audio model that hears the whole clip at once. Apple's live text stays for the
pill and the early warm-up, and is the fallback when the model is slow or offline.

    rec = ClipRecorder()            fed from the microphone tap (any rate, float samples)
    rec.feed(samples, rate)         while the key is held
    text = rec.finish(timeout)      key up: the clip's words, "" for silence, None when no model answered in time

Which model (`SPACEDIVE_STT`, default `auto`):
    auto                     OpenRouter google/gemini-3.1-flash-lite with the OpenRouter key (the key every user has),
                             else Gemini direct with GEMINI_API_KEY, else a local whisper-server if one runs;
                             local mode: only the local whisper-server (audio never leaves the Mac)
    openrouter:<model>       any OpenRouter model that takes audio
    gemini:<model>           Google's API directly
    whisper-local            whisper-server on 127.0.0.1 (spacedive/voice/stt.py)
    off | apple              no clip model: Apple's final, as before

Measured 16 Dec 2026 on 14 `say` clips (English, German, mixed, URLs, names, pauses; scripts/bench_stt.py):
gemini-3.1-flash-lite with the word list 0.98 of key words right at 0.83 s median (OpenRouter) / 0.93 s (Gemini);
without the word list 0.87. Whisper small (local) 0.75 at 0.31 s.

Before anything is sent: a clip without one loud enough moment is silence and is never sent (`heard_speech`).
What comes back is cleaned: noise tags ("[BLANK_AUDIO]", "(coughs)", "♪") and Whisper's made-up lines go.
"""
from __future__ import annotations

import base64
import io
import os
import pwd
import re
import threading
import time
import unicodedata
import wave
from typing import Callable

import numpy as np

RATE = 16000
# 16 Dec 2026, scripts/bench_stt.py: 3.5-flash-lite kept more accented English English (16-18/20 vs 14/20) but lost
# key words (0.86 vs 0.93, "stop" became "Stopp"); voxtral-small was fastest (620 ms) but heard "stop" as "Stocks".
OPENROUTER_MODEL = "google/gemini-3.1-flash-lite"
GEMINI_MODEL = "gemini-3.1-flash-lite"
# ElevenLabs Scribe v2 with the word list as key terms, used first when the voice key is there. 16 Dec 2026, `say`
# clips: 674 ms median vs ~1100 ms for gemini-3.1-flash-lite; accented "What is Control Space?" stays English, "stop"
# stays "Stop", German stays German, linkedin.com/in/annameier and github.com/annameier/spacedive come out right.
SCRIBE_MODEL = "scribe_v2"
SCRIBE_URL = "https://api.elevenlabs.io/v1/speech-to-text"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
SILENCE_DBFS = -55.0  # quieter than this in every 30 ms window: nothing was said
SPEECH_DBFS = -42.0  # a 30 ms window louder than this counts as voice for the early start
SOUND_DBFS = -52.0  # softer sound than SPEECH_DBFS still counts as speech going on when it is ...
SOUND_OVER_FLOOR_DB = 8.0  # ... this far above the room's own floor (a quiet trailing word keeps the clip whole)
FLOOR_RISE_S = 30.0  # the room floor climbs slowly (speech never becomes "the room") and drops at once
EARLY_AFTER_S = 0.20  # this much quiet after speech while the key is held: start transcribing what is there
HEDGE_S = 1.2  # no answer by then (p90 is ~1.1 s), or a quick failure: one second request, the first answer wins
HEDGE_MAX_S = 5.0
REFUSED = (401, 402, 403)  # the provider said no to the key (wrong, out of credit, not allowed): asking again won't help
MAX_CLIP_S = 120.0  # longer holds are cut to the last two minutes (a cloud request stays small)

_PROMPT = ("Transcribe this voice command to a computer assistant, word for word, in the language spoken (German stays "
           "German, English stays English, mixed stays mixed; never translate). Write web addresses the way they are "
           "typed: 'linkedin dot com slash in slash anna' becomes linkedin.com/in/anna, 'punkt ch' becomes .ch. Write "
           "names and app names with their usual spelling. Return only the words, no quotes, no comments; an empty "
           "string if nobody speaks. English and German can sound alike ('what is' and 'was ist', 'what is this' and "
           "'was ist das'), and an accent does not change the language: decide from the whole sentence, and if its "
           "grammar and other words are English, write all of it in English.")


# ------------------------------------------------------------------ what was said, before anything is sent

def dbfs(x: np.ndarray) -> float:
    if x.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return -120.0 if rms <= 1e-9 else 20.0 * float(np.log10(rms))


def room_floor(floor: float | None, level: float, seconds: float) -> float:
    """The room's own noise level in dBFS: follows a quieter buffer at once (mostly), a louder one over ~30 s."""
    if floor is None:
        return level
    if level < floor:
        return floor + 0.3 * (level - floor)
    return floor + min(1.0, seconds / FLOOR_RISE_S) * (level - floor)


def heard_speech(samples: np.ndarray, rate: int = RATE) -> bool:
    """False for silence (every 30 ms window below -55 dBFS): such a clip is never sent anywhere."""
    step = max(1, int(rate * 0.03))
    return any(dbfs(samples[i:i + step]) > SILENCE_DBFS for i in range(0, len(samples), step))


# What models write for sounds that are not words: [BLANK_AUDIO], (coughs), *laughs*, ♪ music ♪.
_NOISE_MARKS = re.compile(r"\[.*?\]|\(.*?\)|\*.+?\*|♪+|♫+", re.S)


def clean(text: str) -> str:
    """The spoken words only: noise tags, wrapping quotes and Whisper's made-up lines go; "" when nothing is left."""
    from spacedive.voice.stt import is_ghost

    t = _NOISE_MARKS.sub(" ", text or "")
    t = " ".join(t.split()).strip().strip("\"“”„'`").strip()
    if not any(unicodedata.category(ch)[0] in "LN" for ch in t) or is_ghost(t):
        return ""
    return t


def trim(samples: np.ndarray, rate: int = RATE, pad_s: float = 0.3) -> np.ndarray:
    """Quiet before the first and after the last loud window goes (kept: `pad_s` around the words), so less audio
    is uploaded and heard."""
    step = max(1, int(rate * 0.03))
    loud = [i for i in range(0, len(samples), step) if dbfs(samples[i:i + step]) > SILENCE_DBFS + 8]
    if not loud:
        return samples
    pad = int(pad_s * rate)
    return samples[max(0, loud[0] - pad):min(len(samples), loud[-1] + step + pad)]


def wav16(samples: np.ndarray, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def resample(samples: np.ndarray, src: int, dst: int = RATE) -> np.ndarray:
    if src == dst or samples.size == 0:
        return samples.astype(np.float32, copy=False)
    n = int(len(samples) * dst / src)
    return np.interp(np.arange(n) * (src / dst), np.arange(len(samples)), samples).astype(np.float32)


# ------------------------------------------------------------------ words worth knowing

_HINTS: dict[str, str] = {}


def hints() -> str:
    """Names the model should spell right: the Mac user's full name (and its run-together handle), Spacedive, and
    the apps in /Applications. Nothing else about the person; read once."""
    if "v" in _HINTS:
        return _HINTS["v"]
    words: list[str] = []
    try:
        full = (pwd.getpwuid(os.getuid()).pw_gecos or "").split(",")[0].strip()
        if full:
            words.append(full)
            if " " in full:
                words.append(full.replace(" ", "").lower())
    except Exception:  # noqa: BLE001
        pass
    words.append("Spacedive")
    apps: set[str] = set()
    for d in ("/Applications", "/System/Applications"):
        try:
            apps |= {n[:-4] for n in os.listdir(d) if n.endswith(".app") and not n.startswith(".")}
        except OSError:
            pass
    words += sorted(apps, key=str.lower)[:150]
    extra = (os.environ.get("SPACEDIVE_STT_WORDS") or "").strip()  # comma-separated, set by hand in the env file
    if extra:
        words += [w.strip() for w in extra.split(",") if w.strip()]
    _HINTS["v"] = ", ".join(dict.fromkeys(words))
    return _HINTS["v"]


def names(limit: int = 100) -> list[str]:
    """The same names for the live recogniser, which takes about 100: hand-set words, the person's name, then the
    apps they installed before the ones that came with the Mac."""
    words = [w.strip() for w in hints().split(",") if w.strip()]
    extra = {w.strip() for w in (os.environ.get("SPACEDIVE_STT_WORDS") or "").split(",") if w.strip()}

    def rank(w: str) -> int:
        if w in extra:
            return 0
        if os.path.isdir(f"/System/Applications/{w}.app"):
            return 2
        return 1

    return sorted(words, key=rank)[:limit]


def language_line() -> str:
    """A hint, never a lock: the language the person set, else the Mac's languages ("German or English")."""
    from spacedive import lang

    names = {"en": "English", "de": "German", "fr": "French", "it": "Italian", "es": "Spanish", "pt": "Portuguese",
             "nl": "Dutch"}
    codes: list[str] = []
    if (os.environ.get("SPACEDIVE_LISTEN_LOCALE") or "").strip() or lang._configured_raw():
        codes.append(lang.norm(lang.listen_tag()) or "")  # "auto": no language named, the Mac's languages below
    try:
        from Foundation import NSLocale  # type: ignore

        codes += [lang.norm(str(t)) or "" for t in NSLocale.preferredLanguages()[:3]]
    except Exception:  # noqa: BLE001
        pass
    codes = [c for c in dict.fromkeys(codes) if c]
    if not codes:
        return ""
    return "The speaker may speak " + " or ".join(names.get(c, c) for c in codes) + " (a hint, not the answer)."


def prompt() -> str:
    parts = [_PROMPT, language_line(), f"Words you may hear: {hints()}."]
    return " ".join(p for p in parts if p)


# ------------------------------------------------------------------ the models

class Unavailable(RuntimeError):
    """No clip model can be used now (none set up, local mode without whisper-server, refused by the organisation)."""


class Refused(RuntimeError):
    """The provider answered with an HTTP error; `status` says which (401/402/403: the key was refused)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"clip model HTTP {status}")
        self.status = status


def hedge_after(seconds: float) -> float:
    """When to ask a second time: a long clip takes the model longer (1.2 s for a short command, up to 5 s)."""
    return min(HEDGE_MAX_S, HEDGE_S + 0.05 * max(0.0, seconds))


def wait_for(seconds: float, base: float = 2.5) -> float:
    """How long key up waits for the model before Apple's text is used: 2.5 s plus 0.1 s per second held, at most
    10 s (a 30 s hold gets 5.5 s)."""
    return min(10.0, max(base, base + 0.1 * max(0.0, seconds)))


def choice() -> tuple[str, str]:
    """(vendor, model) for this clip. Raises Unavailable."""
    from spacedive import local

    spec = (os.environ.get("SPACEDIVE_STT") or "auto").strip()
    vendor, _, model = spec.partition(":")
    vendor = vendor.lower()
    if vendor in ("off", "apple", "none", "0"):
        raise Unavailable("clip model off")
    if local.enabled() and vendor != "whisper-local":
        vendor = "whisper-local"  # local mode: the audio never leaves this Mac
    if vendor == "auto":
        if os.environ.get("ELEVENLABS_API_KEY"):
            vendor = "elevenlabs"
        elif os.environ.get("OPENROUTER_API_KEY"):
            vendor = "openrouter"
        elif os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            vendor = "gemini"
        else:
            vendor = "whisper-local"
    if vendor == "elevenlabs":
        if not os.environ.get("ELEVENLABS_API_KEY"):
            raise Unavailable("no ElevenLabs key")
        return vendor, model or SCRIBE_MODEL
    if vendor == "openrouter":
        if not os.environ.get("OPENROUTER_API_KEY"):
            raise Unavailable("no OpenRouter key")
        return vendor, model or OPENROUTER_MODEL
    if vendor == "gemini":
        if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
            raise Unavailable("no Gemini key")
        return vendor, (model or GEMINI_MODEL).removeprefix("google/")
    if vendor == "whisper-local":
        from spacedive import config

        return vendor, f"http://127.0.0.1:{config.WHISPER_PORT}"
    raise Unavailable(f"unknown SPACEDIVE_STT {spec!r}")


_GEMINI_CLIENT = None
_SCRIBE_CLIENT = None


def _scribe_client():  # noqa: ANN202
    global _SCRIBE_CLIENT
    if _SCRIBE_CLIENT is None:
        import httpx

        from spacedive.brain import warm

        _SCRIBE_CLIENT = httpx.Client(timeout=20, limits=warm.limits())
        warm.register(_SCRIBE_CLIENT, SCRIBE_URL)  # warmed when the talk key goes down
    return _SCRIBE_CLIENT


def _gemini_client():  # noqa: ANN202
    global _GEMINI_CLIENT
    if _GEMINI_CLIENT is None:
        import httpx

        try:
            from spacedive.brain import warm
        except ImportError:  # an older build without connection warming
            _GEMINI_CLIENT = httpx.Client(timeout=20, limits=httpx.Limits(keepalive_expiry=30.0))
        else:
            _GEMINI_CLIENT = httpx.Client(timeout=20, limits=warm.limits())
            warm.register(_GEMINI_CLIENT, GEMINI_URL)  # warmed when the talk key goes down
    return _GEMINI_CLIENT


def _allowed(url: str) -> None:
    """Refuses a provider the organisation does not allow (managed Macs only)."""


def transcribe(samples: np.ndarray, rate: int = RATE, *, timeout: float = 8.0) -> str:
    """The words in a 16 kHz float clip. "" for silence (nothing sent). Raises on any failure."""
    if rate != RATE:
        samples, rate = resample(samples, rate), RATE
    if not heard_speech(samples, rate):
        return ""
    vendor, model = choice()
    wav = wav16(trim(samples[-int(MAX_CLIP_S * rate):], rate), rate)
    if vendor == "elevenlabs" and os.environ.get("OPENROUTER_API_KEY") and (os.environ.get("SPACEDIVE_STT") or "auto").strip().lower() == "auto":
        # Scribe is twice as fast, but spells names inside web addresses worse ("linkedin.com/in/annamaya"): the
        # Gemini transcription runs beside it and is used when Scribe heard a web address.
        box: dict = {}

        def other() -> None:
            try:
                box["text"] = _transcribe_with("openrouter", OPENROUTER_MODEL, wav, timeout)
            except Exception as e:  # noqa: BLE001
                box["error"] = e

        t = threading.Thread(target=other, daemon=True, name="spacedive-clip-urls")
        t.start()
        text = _transcribe_with(vendor, model, wav, timeout)
        if _ADDRESS.search(text):
            t.join(timeout)
            if box.get("text"):
                return box["text"]
        return text
    return _transcribe_with(vendor, model, wav, timeout)


_ADDRESS = re.compile(r"\w\.(?:[a-z]{2,})\b|\w/\w", re.I)


def _transcribe_with(vendor: str, model: str, wav: bytes, timeout: float) -> str:
    if vendor == "elevenlabs":
        _allowed(SCRIBE_URL)
        terms = [w.strip()[:48] for w in hints().split(",") if w.strip()][:90]
        r = _scribe_client().post(SCRIBE_URL, timeout=timeout, headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
                                  data={"model_id": model, "tag_audio_events": "false", "keyterms": terms},
                                  files={"file": ("clip.wav", wav, "audio/wav")})
        if r.status_code >= 400:
            raise Refused(r.status_code)
        return clean(r.json().get("text") or "")
    if vendor == "openrouter":
        from spacedive.brain import llm

        url = "https://openrouter.ai/api/v1/chat/completions"
        _allowed(url)
        body = {"model": model, "temperature": 0, "max_tokens": 400, "reasoning": {"effort": "minimal", "exclude": True},
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": prompt()},
                    {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}}]}]}
        r = llm.shared_client().post(url, json=body, timeout=timeout,
                                     headers={"authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"})
        if r.status_code >= 400:
            raise Refused(r.status_code)
        return clean(r.json()["choices"][0]["message"].get("content") or "")
    if vendor == "gemini":
        url = f"{GEMINI_URL}/models/{model}:generateContent"
        _allowed(url)
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        body = {"contents": [{"role": "user", "parts": [
                    {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
                    {"text": prompt()}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 400, "thinkingConfig": {"thinkingBudget": 0}}}
        r = _gemini_client().post(url, json=body, timeout=timeout, headers={"x-goog-api-key": key})
        if r.status_code >= 400:
            raise Refused(r.status_code)
        parts = [p.get("text", "") for c in r.json().get("candidates", []) for p in c.get("content", {}).get("parts", [])
                 if not p.get("thought")]
        return clean("".join(parts))
    # whisper-local: loopback only, nothing leaves the Mac
    import httpx

    server = _LOCAL.get("server")
    if server is not None and not _LOCAL["ready"].is_set():
        raise Unavailable("the on-device speech model is still starting")
    data = {"response_format": "json", "temperature": "0.0", "no_timestamps": "true",
            "language": _whisper_language(getattr(server, "model", None))}
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(timeout, connect=0.5)) as c:
            r = c.post(model + "/inference", files={"file": ("clip.wav", wav, "audio/wav")}, data=data)
    except httpx.TransportError as exc:
        raise Unavailable("no whisper-server running") from exc
    r.raise_for_status()
    return clean(r.json().get("text") or "")


def _whisper_language(model=None) -> str:  # noqa: ANN001
    try:
        from spacedive.voice.stt import _whisper_language as wl

        return wl(model)
    except Exception:  # noqa: BLE001
        return "auto"


# ------------------------------------------------------------------ the on-device model, started when first needed

_LOCAL: dict = {"server": None, "ready": threading.Event(), "lock": threading.Lock(), "failed": False}


def _start_local(model, starter=None) -> None:  # noqa: ANN001
    """Starts whisper-server on loopback with the downloaded model, once, in the background (it takes a few seconds:
    the holds before it is up use Apple's text). Stopped when Spacedive quits."""
    with _LOCAL["lock"]:
        if _LOCAL["server"] is not None:
            return
        from spacedive.voice.stt import WhisperServer

        server = (starter or WhisperServer)(model=model)
        _LOCAL["server"] = server

    def run() -> None:
        try:
            server.start()
        except (Exception, SystemExit) as e:  # noqa: BLE001  (no local model then; Apple's text is used)
            print(f"  ! on-device speech model did not start: {e}", flush=True)
            with _LOCAL["lock"]:
                _LOCAL["server"], _LOCAL["failed"] = None, True  # not tried again on every hold
            return
        import atexit

        atexit.register(server.stop)
        _LOCAL["ready"].set()
        print(f"  · on-device speech model ready ({model.name})", flush=True)

    threading.Thread(target=run, daemon=True, name="spacedive-whisper-start").start()


# ------------------------------------------------------------------ one hold

class ClipRecorder:
    """Records one hold from the microphone tap and turns it into text when the key goes up.

    Early start: when the speaker goes quiet for EARLY_AFTER_S while still holding, what was said so far is sent at
    once. If nothing more is said before the key goes up, that answer is the one used, so most of the model's time
    is spent while the finger is still on the key."""

    def __init__(self, transcriber: Callable[[np.ndarray, int], str] | None = None, *, early: bool = True) -> None:
        self._transcribe = transcriber or (lambda s, r: transcribe(s, r, timeout=max(8.0, wait_for(len(s) / r) + 2.0)))
        self.on_early: Callable[[str], object] | None = None  # the early words, while the key is still held
        self.early = early and (os.environ.get("SPACEDIVE_STT_EARLY") or "on").strip().lower() not in ("0", "off", "no")
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._rate = 0
        self._n = 0  # samples recorded
        self._voice_end = 0  # sample index where the last loud window ended
        self._voiced = False
        self._signal = False  # any sample that is not exactly zero (a muted or dead input gives only zeros)
        self._sound_end = 0  # sample index where the last buffer above the room floor ended (soft words too)
        self._floor_db: float | None = None
        self._closed = False
        self._early_at = -1  # sample count the early request covers
        self._early: _Job | None = None
        self.used_early = False
        self.last_error = ""  # why the model gave no words this hold ("clip model HTTP 401", "offline" …)
        self.refused = 0  # 401/402/403 when the provider refused the key this hold, else 0
        self.started_at = time.monotonic()
        self._seg0 = 0  # sample count at the last cut (continuous listening)

    # -- the microphone side (audio thread: never blocks)

    def feed(self, samples: np.ndarray, rate: int) -> None:
        if samples.size == 0:
            return
        with self._lock:
            if self._closed:
                return
            if self._rate and rate != self._rate:  # the device changed mid-hold: keep one rate
                samples = resample(samples, rate, self._rate)
            else:
                self._rate = rate
            self._chunks.append(samples.astype(np.float32, copy=True))
            self._n += len(samples)
            if not self._signal and np.any(samples):
                self._signal = True
            level = dbfs(samples)
            if level > SPEECH_DBFS:
                self._voiced = True
                self._voice_end = self._n
            if level > max(SOUND_DBFS, (self._floor_db if self._floor_db is not None else -120.0) + SOUND_OVER_FLOOR_DB):
                self._sound_end = self._n
            self._floor_db = room_floor(self._floor_db, level, len(samples) / (self._rate or RATE))
            start_early = (self.early and self._voiced and self._early_at < self._voice_end
                           and (self._n - self._voice_end) >= EARLY_AFTER_S * self._rate)
            if start_early:
                self._early_at = self._voice_end
                clip, r = self._clip_unlocked(), self._rate
                self._early = _Job(self._early_words, clip, r)

    def _early_words(self, samples: np.ndarray, rate: int) -> str:
        """The early transcription; its words go to `on_early` at once (the quick reply starts on them)."""
        text = self._transcribe(samples, rate)
        cb = self.on_early
        if text and cb is not None:
            try:
                cb(text)
            except Exception as e:  # noqa: BLE001  (a listener never breaks the transcription)
                print(f"  ! early words: {e}", flush=True)
        return text

    def cut(self) -> tuple[np.ndarray, int]:
        """Continuous listening: the audio since the last cut is one prompt (returned); recording goes on, and key up
        only turns what comes after it into text."""
        with self._lock:
            clip, rate = self._clip_unlocked(), (self._rate or RATE)
            self._chunks = []
            self._seg0 = self._n
            self._early, self._early_at = None, self._n  # an early answer covered the old words only
        return clip, rate

    def digital_silence(self) -> bool:
        """The whole hold was exactly zero: the input is muted, unplugged or dead (not a quiet room)."""
        with self._lock:
            return self._n > 0 and not self._signal

    def seconds(self) -> float:
        with self._lock:
            return (self._n - self._seg0) / self._rate if self._rate else 0.0

    def _clip_unlocked(self) -> np.ndarray:
        return np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.float32)

    def samples(self) -> tuple[np.ndarray, int]:
        with self._lock:
            return self._clip_unlocked(), (self._rate or RATE)

    # -- the key side

    def finish(self, timeout: float) -> str | None:
        """Key up. The clip's words; "" when nothing was said; None when no model answered within `timeout`
        (`last_error` and `refused` then say why)."""
        with self._lock:
            self._closed = True
            clip, rate = self._clip_unlocked(), (self._rate or RATE)
            # The early answer covers the whole clip only when nothing, not even a soft word, came after it.
            early = (self._early if (self._early is not None and self._early_at >= max(self._voice_end, self._sound_end))
                     else None)
        if clip.size == 0:
            return ""
        hedge = hedge_after(len(clip) / rate)
        deadline = time.monotonic() + timeout
        jobs: list[_Job] = []
        try:
            if early is not None:  # nothing said since the early request: its answer is the whole clip's
                jobs.append(early)
                text = early.result(max(0.0, early.started + hedge - time.monotonic()))
                if text is None and not early.final:
                    jobs.append(_Job(self._transcribe, clip, rate))
                    text = _first(jobs[-2:], deadline)  # hedge
                if text is not None:
                    self.used_early = True
                    return text
                if early.final:
                    return None
                deadline = time.monotonic() + max(0.3, deadline - time.monotonic())
            job = _Job(self._transcribe, clip, rate)
            jobs.append(job)
            text = job.result(min(hedge, timeout))
            if text is None and not job.final and time.monotonic() < deadline:
                jobs.append(_Job(self._transcribe, clip, rate))
                text = _first(jobs[-2:], deadline)  # slow or failed: ask once more
            return text
        finally:
            failed = [j for j in jobs if j.error]
            if failed:
                self.last_error = failed[-1].error
                self.refused = next((j.status for j in failed if j.status in REFUSED), 0)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._chunks = []


class _Job:
    """One transcription on its own thread; result() waits at most `timeout`, None on failure or timeout."""

    def __init__(self, fn: Callable[[np.ndarray, int], str], clip: np.ndarray, rate: int) -> None:
        self.started = time.monotonic()
        self._done = threading.Event()
        self.text: str | None = None
        self.error = ""
        self.unavailable = False  # no model can be asked: asking again will not help
        self.status = 0  # the provider's HTTP error, when it answered with one

        def run() -> None:
            try:
                self.text = fn(clip, rate)
            except Unavailable as e:
                self.error = str(e)
                self.unavailable = True
            except Refused as e:
                self.error, self.status = str(e), e.status
                print(f"  ! clip transcription failed: {self.error}", flush=True)
            except Exception as e:  # noqa: BLE001  (the caller falls back to Apple's words)
                self.error = f"{type(e).__name__}: {str(e)[:120]}"
                print(f"  ! clip transcription failed: {self.error}", flush=True)
            finally:
                self._done.set()

        threading.Thread(target=run, daemon=True, name="spacedive-clip").start()

    @property
    def done(self) -> bool:
        return self._done.is_set()

    @property
    def final(self) -> bool:
        """Failed in a way a second request will not fix: no model, or the key was refused."""
        return self.unavailable or self.status in REFUSED

    def result(self, timeout: float) -> str | None:
        if not self._done.wait(max(0.0, timeout)):
            return None
        return self.text


def _first(jobs: list[_Job], deadline: float) -> str | None:
    """The first answer among `jobs` before `deadline`; None when all failed or time ran out."""
    while time.monotonic() < deadline:
        for j in jobs:
            if j.done and j.text is not None:
                return j.text
        if all(j.done for j in jobs):
            return None
        time.sleep(0.01)
    return None


def available(starter=None) -> bool:  # noqa: ANN001
    """A clip model can be asked now (does not touch the network). The on-device one needs whisper-server and the
    downloaded model file; it is started here, in the background, the first time it is picked."""
    try:
        vendor, url = choice()
    except Unavailable:
        return False
    if vendor != "whisper-local":
        return True
    if _LOCAL["server"] is not None:
        return True
    if _LOCAL["failed"]:
        return False
    import shutil

    from spacedive import speech_model

    model = speech_model.usable()
    if model is None or not shutil.which("whisper-server"):
        return False
    _start_local(model, starter)
    return True
