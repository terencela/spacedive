"""Microphone capture with energy-based voice activity detection and endpointing."""
from __future__ import annotations

import queue
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np
import sounddevice as sd

from spacedive import config

FRAME_MS = 30
FRAME = config.SAMPLE_RATE * FRAME_MS // 1000


@dataclass
class VADConfig:
    start_frames: int = 3          # consecutive loud frames to start
    end_silence_ms: int = 800      # silence that ends an utterance (a breath mid-sentence is shorter)
    min_speech_ms: int = 250
    max_speech_ms: int = 20000      # a long sentence stays one utterance
    pre_roll_ms: int = 240         # audio kept from before speech start
    threshold_mult: float = 3.5    # loudness over noise floor
    floor_min: float = 0.004
    gate_tail_ms: int = 450        # after the assistant stops speaking, the mic stays deaf this long


MAX_CHANNELS = 8


def input_channels(device: int | str | None = None) -> int:
    """How many input channels to open (all of them, up to MAX_CHANNELS): the voice can sit on any input."""
    try:
        n = int(sd.query_devices(device, "input")["max_input_channels"])
    except Exception:  # noqa: BLE001
        return 1
    return max(1, min(n, MAX_CHANNELS))


class Stall:
    """Says when a rolling transcript stopped changing: `update(text)` with each partial, call it to ask.

    True after `seconds` without a change, so an utterance ends on a real pause in the words even when the room
    stays loud (TV, fan) and the energy never drops."""

    def __init__(self, seconds: float = 2.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.seconds, self.clock = seconds, clock
        self.text, self.at = "", clock()

    def update(self, text: str) -> None:
        text = " ".join((text or "").split())
        if text != self.text:
            self.text, self.at = text, self.clock()

    def reset(self) -> None:
        self.text, self.at = "", self.clock()

    def __call__(self) -> bool:
        return bool(self.text) and self.clock() - self.at >= self.seconds


class Listener:
    """Yields float32 16 kHz mono utterances (the loudest input channel). Call `pause()` while the assistant
    speaks, or set `gate` (e.g. the speaker's `speaking`): while it is True, and a short tail after, the mic is deaf."""

    def __init__(self, device: int | str | None = None, vad: VADConfig | None = None,
                 gate: Callable[[], bool] | None = None) -> None:
        from spacedive.pointer.level import LoudestChannel

        self.vad = vad or VADConfig()
        self.q: queue.Queue[np.ndarray] = queue.Queue()
        self.paused_until = 0.0
        self.noise = 0.01
        self.gate = gate
        self.on_speech_start = None  # optional callback fired when an utterance begins
        self.on_level = None  # optional callback(0..1) with each frame's level while speech is heard (buddy waveform)
        self._pick = LoudestChannel()
        self.stream = sd.InputStream(
            samplerate=config.SAMPLE_RATE, channels=input_channels(device), dtype="float32", blocksize=FRAME,
            device=device, callback=self._cb,
        )

    def _cb(self, indata, frames, t, status) -> None:  # noqa: ANN001
        self.q.put(self._pick.pick(indata.T).copy())

    def _deaf(self) -> bool:
        """The assistant is speaking (gate), or was a moment ago, or `pause()` is on: frames are dropped."""
        gate = getattr(self, "gate", None)
        if gate is not None:
            try:
                speaking = bool(gate())
            except Exception:  # noqa: BLE001
                speaking = False
            if speaking:
                self.pause(self.vad.gate_tail_ms / 1000.0)
                return True
        return time.monotonic() < self.paused_until

    def start(self) -> None:
        self.stream.start()

    def stop(self) -> None:
        self.stream.stop()
        self.stream.close()

    def pause(self, seconds: float) -> None:
        self.paused_until = max(self.paused_until, time.monotonic() + seconds)

    def drain(self) -> None:
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def _level(self, rms: float) -> None:
        if self.on_level is not None:
            try:
                from spacedive.pointer.level import rms_to_level

                self.on_level(rms_to_level(rms))
            except Exception:  # noqa: BLE001  (feedback only)
                pass

    def next_utterance(self) -> np.ndarray:
        v = self.vad
        pre_n = v.pre_roll_ms // FRAME_MS
        ring: list[np.ndarray] = []
        speech: list[np.ndarray] = []
        loud_run = 0
        silence_ms = 0
        in_speech = False
        while True:
            frame = self.q.get()
            if self._deaf():
                ring.clear(); speech.clear(); in_speech = False; loud_run = 0
                continue
            rms = float(np.sqrt(np.mean(frame * frame)) + 1e-9)
            if not in_speech:
                # adaptive noise floor (slow up, fast down)
                self.noise = self.noise * 0.98 + rms * 0.02 if rms > self.noise else self.noise * 0.9 + rms * 0.1
            thresh = max(v.floor_min, self.noise * v.threshold_mult)
            loud = rms > thresh
            if not in_speech:
                ring.append(frame)
                if len(ring) > pre_n:
                    ring.pop(0)
                loud_run = loud_run + 1 if loud else 0
                if loud_run >= v.start_frames:
                    in_speech = True
                    speech = list(ring)
                    silence_ms = 0
                    if self.on_speech_start:
                        try:
                            self.on_speech_start()
                        except Exception:
                            pass
                continue
            speech.append(frame)
            self._level(rms)
            silence_ms = 0 if loud else silence_ms + FRAME_MS
            dur = len(speech) * FRAME_MS
            if silence_ms >= v.end_silence_ms or dur >= v.max_speech_ms:
                if dur - silence_ms >= v.min_speech_ms:
                    self._level(0.0)
                    return np.concatenate(speech)
                ring.clear(); speech.clear(); in_speech = False; loud_run = 0

    def next_utterance_with_partials(
        self,
        on_partial,
        *,
        partial_every_ms: int = 450,
        stalled: Callable[[], bool] | None = None,
    ) -> np.ndarray:
        """Like next_utterance, but invoke on_partial(pcm_so_far) while the user is still speaking.

        Used for mid-sentence open_app (whisper rolling transcript → PartialController). `stalled` (a `Stall` fed
        with the rolling text) ends the utterance when the words stopped changing though the room stays loud.
        """
        v = self.vad
        pre_n = v.pre_roll_ms // FRAME_MS
        ring: list[np.ndarray] = []
        speech: list[np.ndarray] = []
        loud_run = 0
        silence_ms = 0
        in_speech = False
        last_partial_at = 0.0
        while True:
            frame = self.q.get()
            if self._deaf():
                ring.clear(); speech.clear(); in_speech = False; loud_run = 0
                continue
            rms = float(np.sqrt(np.mean(frame * frame)) + 1e-9)
            if not in_speech:
                self.noise = self.noise * 0.98 + rms * 0.02 if rms > self.noise else self.noise * 0.9 + rms * 0.1
            thresh = max(v.floor_min, self.noise * v.threshold_mult)
            loud = rms > thresh
            if not in_speech:
                ring.append(frame)
                if len(ring) > pre_n:
                    ring.pop(0)
                loud_run = loud_run + 1 if loud else 0
                if loud_run >= v.start_frames:
                    in_speech = True
                    speech = list(ring)
                    silence_ms = 0
                    last_partial_at = time.monotonic()
                    if self.on_speech_start:
                        try:
                            self.on_speech_start()
                        except Exception:
                            pass
                continue
            speech.append(frame)
            self._level(rms)
            silence_ms = 0 if loud else silence_ms + FRAME_MS
            dur = len(speech) * FRAME_MS
            now = time.monotonic()
            if on_partial and (now - last_partial_at) * 1000 >= partial_every_ms and dur >= 600:
                last_partial_at = now
                try:
                    on_partial(np.concatenate(speech))
                except Exception:
                    pass
            stall = False
            if stalled is not None and dur > 1000:
                try:
                    stall = bool(stalled())
                except Exception:  # noqa: BLE001
                    stall = False
            if silence_ms >= v.end_silence_ms or dur >= v.max_speech_ms or stall:
                if dur - silence_ms >= v.min_speech_ms:
                    self._level(0.0)
                    return np.concatenate(speech)
                ring.clear(); speech.clear(); in_speech = False; loud_run = 0
