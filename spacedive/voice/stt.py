"""Speech to text via whisper.cpp's `whisper-server` (Metal accelerated, model stays loaded).

The server starts with `-l auto` (an English-only *.en model still answers in English). Each request sends the
language the user set, else "auto". Made-up words on silence ("Thank you.", "Untertitel im Auftrag des ZDF")
are dropped by is_ghost(), whatever their case or punctuation.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import time
import unicodedata
import wave

import httpx
import numpy as np

from spacedive import config

# Whisper makes these up on near-silent audio (subtitle credits from its training data). Compared after
# ghost_key(): case, punctuation and extra spaces do not matter ("Thank you." == "thank you" == "THANK YOU!").
_GHOSTS = {
    "", "blank audio", "silence", "inaudible", "music", "applause", "laughter", "no speech",
    "you", "bye", "thank you", "thanks", "thank you very much", "thank you so much", "thanks for watching",
    "thank you for watching", "thanks for watching and see you next time", "please subscribe", "subscribe",
    "like and subscribe", "see you next time",
    "vielen dank", "danke", "danke schön", "danke fürs zuschauen", "bis zum nächsten mal", "tschüss",
    "merci", "merci beaucoup", "merci d avoir regardé", "grazie", "grazie per la visione", "gracias",
    "gracias por ver el video",
}
# Credit lines that start like this are never a command ("Untertitel im Auftrag des ZDF, 2017", "Untertitel der
# Amara.org-Community", "Sous-titres réalisés par la communauté d'Amara.org", "Subtitles by …").
_GHOST_PREFIXES = ("untertitel", "untertitelung", "subtitles by", "subtitled by", "captions by", "sous titres",
                   "sous titrage", "sottotitoli", "subtítulos", "subtitulos", "transcribed by", "transcription by")
_GHOST_PARTS = ("amara org", "zdf 20", "swr 20")  # inside a short line: a subtitle credit
_PUNCT = re.compile(r"[^\w\s]|_", re.UNICODE)


def ghost_key(text: str) -> str:
    """Lowercase, punctuation and brackets gone, spaces collapsed: "[BLANK_AUDIO]" → "blank audio"."""
    t = unicodedata.normalize("NFKC", text or "").replace("_", " ").replace("’", " ").replace("'", " ")
    return " ".join(_PUNCT.sub(" ", t).lower().split())


def is_ghost(text: str) -> bool:
    """True for Whisper's made-up words on silence, whatever their case or punctuation."""
    k = ghost_key(text)
    if len(k) < 2 or k in _GHOSTS:
        return True
    if k.startswith(_GHOST_PREFIXES):
        return True
    return len(k.split()) <= 12 and any(p in k for p in _GHOST_PARTS)


def _whisper_language(model=None) -> str:  # noqa: ANN001
    """The `language` sent with each request. English-only models (*.en.bin) always get "en". Multilingual models
    get the language the user set (SPACEDIVE_LISTEN_LOCALE / SPACEDIVE_LANG), else "auto": Whisper hears which
    language it is, so German, French or Italian commands work without a setting. `model`: the file the server
    runs (default config.WHISPER_MODEL)."""
    if ".en." in (model or config.WHISPER_MODEL).name:
        return "en"
    from spacedive import lang

    if (os.environ.get("SPACEDIVE_LISTEN_LOCALE") or "").strip() or lang._configured_raw():
        return lang.norm(lang.listen_tag()) or "auto"  # "auto" / "detect" as the listening language: Whisper hears it
    return "auto"


def _wav_bytes(pcm: np.ndarray, rate: int = config.SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(pcm, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


class WhisperServer:
    def __init__(self, port: int = config.WHISPER_PORT, model=None) -> None:  # noqa: ANN001
        self.model = model or config.WHISPER_MODEL  # the ggml file it loads (spacedive/speech_model.py picks one)
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.proc: subprocess.Popen | None = None
        self.http = httpx.Client(timeout=30.0)

    def _alive(self) -> bool:
        try:
            r = self.http.get(self.url + "/", timeout=1.0)
            return r.status_code < 500
        except Exception:
            return False

    def start(self) -> None:
        if self._alive():
            return
        exe = shutil.which("whisper-server")
        if not exe:
            raise SystemExit("whisper-server not found: brew install whisper-cpp")
        if not self.model.exists():
            raise SystemExit(f"Whisper model missing: {self.model}\n"
                             "  curl -L -o models/ggml-base.en.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin")
        self.proc = subprocess.Popen(
            [exe, "-m", str(self.model), "--host", "127.0.0.1", "--port", str(self.port),
             "-t", str(config.WHISPER_THREADS), "-l", "auto", "-nt"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(200):
            if self._alive():
                self._warm_up()
                return
            time.sleep(0.05)
        raise SystemExit("whisper-server failed to start")

    def _warm_up(self) -> None:
        """First inference compiles Metal shaders (~2 s); pay that before the user speaks."""
        tone = 0.05 * np.sin(np.linspace(0, 2 * np.pi * 220 * 0.6, int(config.SAMPLE_RATE * 0.6)))
        try:
            self.transcribe(tone.astype(np.float32))
        except Exception:
            pass

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def transcribe(self, pcm: np.ndarray) -> str:
        files = {"file": ("audio.wav", _wav_bytes(pcm), "audio/wav")}
        data = {"response_format": "json", "temperature": "0.0", "no_timestamps": "true",
                "language": _whisper_language(self.model)}
        r = self.http.post(self.url + "/inference", files=files, data=data)
        r.raise_for_status()
        from spacedive.voice.clip import clean  # noise tags ("(coughing)", "[BLANK_AUDIO]", "♪") and made-up lines go

        return clean(r.json().get("text") or "")
