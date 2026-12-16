"""Barge-in: talk over Spacedive's spoken reply to cut it off.

Always on: pressing the talk key while Spacedive speaks stops the speech at once and starts listening.
Opt-in by voice (AUTODO_BARGE_IN=voice, best with headphones): while Spacedive speaks, the mic is
watched; about a quarter second of speech louder than the threshold stops the reply. Without
headphones the Mac hears its own voice, which is why voice barge-in is not the default.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable

import numpy as np

THRESHOLD = float(os.environ.get("AUTODO_BARGE_IN_RMS", "0.04"))
NEEDED = 5  # frames of 50 ms above the threshold = 0.25 s of speech


class LoudRun:
    """Counts consecutive loud frames; True once NEEDED in a row arrive."""

    def __init__(self, threshold: float = THRESHOLD, needed: int = NEEDED) -> None:
        self.threshold, self.needed, self.run = threshold, needed, 0

    def feed(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(np.square(frame)))) if frame.size else 0.0
        self.run = self.run + 1 if rms >= self.threshold else 0
        return self.run >= self.needed


def enabled() -> bool:
    return os.environ.get("AUTODO_BARGE_IN", "key") == "voice"


def watch(speaking: Callable[[], bool], interrupt: Callable[[], None], *, rate: int = 16000) -> threading.Thread:
    """Background thread: while speaking() is true, read the mic and interrupt() on sustained speech."""

    def loop() -> None:
        import sounddevice as sd

        from spacedive.pointer.level import LoudestChannel
        from spacedive.voice.audio import input_channels

        while True:
            if not speaking():
                time.sleep(0.1)
                continue
            run = LoudRun()
            pick = LoudestChannel()  # the voice can sit on any input of an audio interface
            try:
                with sd.InputStream(samplerate=rate, channels=input_channels(), dtype="float32",
                                    blocksize=rate // 20) as stream:
                    while speaking():
                        frame, _ = stream.read(rate // 20)
                        if run.feed(pick.pick(frame.T)):
                            print("  ✋ barge-in: stopped speaking", flush=True)
                            interrupt()
                            break
            except Exception as e:  # noqa: BLE001  (no mic permission: key barge-in still works)
                print(f"  ! barge-in: {e}")
                return

    t = threading.Thread(target=loop, daemon=True, name="barge-in")
    t.start()
    return t
