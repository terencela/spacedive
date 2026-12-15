"""Voice level for the buddy's waveform: microphone while listening, the reply while speaking.

Levels are 0..1 (silence → 0, normal speech ≈ 0.4–0.7). The buddy gets them at most `HZ` times a second.
"""
from __future__ import annotations

import math
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable

HZ = 30.0
FLOOR_DB = -50.0  # quieter than this is 0
KEEPALIVE_S = 0.1  # a held level is repeated this often (the buddy drops levels older than 0.25 s)


def rms_to_level(rms: float) -> float:
    """RMS of float samples (-1..1) → 0..1 on a dB scale (-50 dB → 0, 0 dB → 1)."""
    if not rms or rms <= 0 or not math.isfinite(rms):
        return 0.0
    db = 20.0 * math.log10(rms)
    return max(0.0, min(1.0, (db - FLOOR_DB) / -FLOOR_DB))


def pcm_rms(samples) -> float:  # noqa: ANN001  (numpy array)
    import numpy as np

    if samples is None or len(samples) == 0:
        return 0.0
    a = np.asarray(samples, dtype=np.float32)
    return float(np.sqrt(np.mean(a * a)))


def buffer_rms(buffer) -> float:  # noqa: ANN001  (AVAudioPCMBuffer from an AVAudioEngine tap)
    """RMS of the first channel of an AVAudioPCMBuffer, without copying through Python floats."""
    import numpy as np

    n = int(buffer.frameLength())
    data = buffer.floatChannelData()
    if not n or data is None:
        return 0.0
    ch = data[0]
    try:
        a = np.frombuffer(ch.as_buffer(n), dtype=np.float32, count=n)
    except Exception:  # noqa: BLE001  (older PyObjC: slice the varlist)
        a = np.asarray(ch[0:n], dtype=np.float32)
    return pcm_rms(a)


class Throttle:
    """Passes a level on at most `hz` times a second; repeats of (almost) the same value are dropped.

    A drop to 0 always goes through (with the rate limit lifted), so the waveform never stays up after you stop.
    """

    def __init__(self, send: Callable[[float], object], hz: float = HZ, clock: Callable[[], float] = time.monotonic,
                 min_delta: float = 0.01) -> None:
        self.send = send
        self.interval = 1.0 / hz
        self.clock = clock
        self.min_delta = min_delta
        self.last_at = -1e9
        self.last: float | None = None
        self._lock = threading.Lock()

    def __call__(self, value: float) -> bool:
        v = round(max(0.0, min(1.0, float(value))), 3)
        with self._lock:
            now = self.clock()
            if self.last is not None and abs(v - self.last) < self.min_delta and not (v == 0.0 and self.last != 0.0):
                # Same value again: skip it, but repeat a held non-zero level every KEEPALIVE_S (the buddy lets
                # a level older than 0.25 s fall to 0, so a steady voice must not go quiet on screen).
                if v == 0.0 or now - self.last_at < KEEPALIVE_S:
                    return False
            if now - self.last_at < self.interval and not (v == 0.0 and self.last):
                return False
            self.last_at, self.last = now, v
        self.send(v)
        return True

    def reset(self) -> None:
        with self._lock:
            self.last_at, self.last = -1e9, None


def wav_envelope(path: Path, hz: float = HZ) -> list[float] | None:
    """Level per 1/hz s of a WAV file (Kokoro, Piper and cached replies), or None if it is not a readable WAV."""
    import numpy as np

    try:
        with wave.open(str(path), "rb") as w:
            width, chans, rate, n = w.getsampwidth(), w.getnchannels(), w.getframerate(), w.getnframes()
            raw = w.readframes(n)
    except (wave.Error, OSError, EOFError):
        return None
    dtype = {1: np.uint8, 2: np.int16, 4: np.int32}.get(width)
    if dtype is None or not rate:
        return None
    a = np.frombuffer(raw, dtype=dtype).astype(np.float32)
    if width == 1:
        a = (a - 128.0) / 128.0
    else:
        a /= float(2 ** (8 * width - 1))
    if chans > 1:
        a = a[: len(a) // chans * chans].reshape(-1, chans).mean(axis=1)
    step = max(1, int(rate / hz))
    return [rms_to_level(pcm_rms(a[i:i + step])) for i in range(0, len(a), step)]


def synthetic_level(t: float) -> float:
    """A speech-like level (syllables ~4 Hz, phrases ~0.7 Hz) for audio we cannot read (live `say`, mp3)."""
    syl = (math.sin(t * 2 * math.pi * 4.1) + 1) / 2
    phrase = (math.sin(t * 2 * math.pi * 0.7 + 1.3) + 1) / 2
    return round(0.15 + 0.45 * syl * (0.4 + 0.6 * phrase), 3)


def follow_playback(proc: subprocess.Popen, path: Path | None, sink: Callable[[float], object], hz: float = HZ,
                    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> threading.Thread:
    """While `proc` plays, send the reply's level to `sink` (from the WAV when there is one), then 0."""
    env = wav_envelope(path, hz) if path is not None and Path(path).suffix.lower() == ".wav" else None

    def run() -> None:
        t0 = clock()
        try:
            while proc.poll() is None:
                t = clock() - t0
                if env is not None:
                    i = int(t * hz)
                    v = env[i] if i < len(env) else 0.0
                else:
                    v = synthetic_level(t)
                sink(v)
                sleep(1.0 / hz)
        finally:
            sink(0.0)

    th = threading.Thread(target=run, daemon=True, name="tts-level")
    th.start()
    return th
