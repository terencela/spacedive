"""Frames in, audio in, audio out.

- WindowFrames: the frontmost window via Quartz CGWindowListCreateImage (fallback `screencapture -l <window>`),
  scaled so the long side is ≤ SPACEDIVE_LIVE_MAX_SIDE (default 1024) and encoded as JPEG with ImageIO.
- FileFrames: a fixture image (tests, smoke test). Never touches the screen.
- MicSource: 16 kHz 16-bit mono from the default input in 40 ms chunks. FileAudio: a WAV file paced in real time.
- SpeakerPlayer: 24 kHz 16-bit playback as chunks arrive; clear() drops everything queued (barge-in).
- NullPlayer: collects audio, plays nothing.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from spacedive.live.tools import Geometry

CHUNK_MS = 40


@dataclass
class Frame:
    jpeg: bytes
    geometry: Geometry
    app: str = ""

    @property
    def digest(self) -> str:
        return hashlib.sha1(self.jpeg).hexdigest()


# ---------------------------------------------------------------- images

def load_cgimage(data: bytes) -> Any:
    import Quartz  # type: ignore
    from Foundation import NSData  # type: ignore

    src = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(data, len(data)), None)
    if src is None:
        raise ValueError("not an image")
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if img is None:
        raise ValueError("not an image")
    return img


def encode_jpeg(img: Any, max_side: int = 1024, quality: float = 0.7) -> tuple[bytes, int, int]:
    """CGImage → (JPEG bytes, width, height), long side ≤ max_side. Pure ImageIO, no screen access."""
    import Quartz  # type: ignore
    from Foundation import NSMutableData  # type: ignore

    w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    scale = min(1.0, max_side / max(w, h))
    tw, th = max(1, round(w * scale)), max(1, round(h * scale))
    if (tw, th) != (w, h):
        cs = Quartz.CGColorSpaceCreateDeviceRGB()
        ctx = Quartz.CGBitmapContextCreate(None, tw, th, 8, 0, cs, Quartz.kCGImageAlphaNoneSkipLast)
        Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationHigh)
        Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, tw, th), img)
        img = Quartz.CGBitmapContextCreateImage(ctx)
    data = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
    Quartz.CGImageDestinationAddImage(dest, img, {Quartz.kCGImageDestinationLossyCompressionQuality: quality})
    if not Quartz.CGImageDestinationFinalize(dest):
        raise RuntimeError("JPEG encoding failed")
    return bytes(data), tw, th


def max_side() -> int:
    return int(os.environ.get("SPACEDIVE_LIVE_MAX_SIDE", "1024"))


class FileFrames:
    """A fixture image as the 'screen'. geometry: where it pretends to sit on screen (points)."""

    def __init__(self, path: str | Path, origin: tuple[float, float] = (0, 0), points: tuple[float, float] | None = None) -> None:
        img = load_cgimage(Path(path).read_bytes())
        import Quartz  # type: ignore

        w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
        self.jpeg, iw, ih = encode_jpeg(img, max_side())
        pw, ph = points or (w, h)
        self.frame = Frame(self.jpeg, Geometry(origin[0], origin[1], pw, ph, iw, ih), app="Fixture")

    def grab(self) -> Frame | None:
        return self.frame


def front_window() -> tuple[int, int, dict[str, float], str] | None:
    """(window id, pid, bounds in points, owner name) of the frontmost app's front normal window."""
    import Quartz  # type: ignore

    from spacedive.act import actions

    pid = actions.frontmost_pid()
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        if int(w.get("kCGWindowOwnerPID", -1)) != pid or int(w.get("kCGWindowLayer", 1)) != 0:
            continue
        b = w.get("kCGWindowBounds") or {}
        if float(b.get("Width", 0)) < 50 or float(b.get("Height", 0)) < 50:
            continue
        bounds = {k: float(b[k]) for k in ("X", "Y", "Width", "Height")}
        return int(w["kCGWindowNumber"]), pid, bounds, str(w.get("kCGWindowOwnerName", ""))
    return None


class WindowFrames:
    """The frontmost window, live. Needs Screen Recording permission for the app running Spacedive."""

    def grab(self) -> Frame | None:
        import Quartz  # type: ignore

        found = front_window()
        if not found:
            return None
        wid, _pid, b, owner = found
        img = None
        try:
            img = Quartz.CGWindowListCreateImage(
                Quartz.CGRectNull, Quartz.kCGWindowListOptionIncludingWindow, wid,
                Quartz.kCGWindowImageBoundsIgnoreFraming | Quartz.kCGWindowImageNominalResolution)
        except Exception:  # noqa: BLE001  (removed from newer SDKs: use screencapture)
            img = None
        if img is None:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
                path = Path(f.name)
            subprocess.run(["screencapture", "-x", "-o", "-l", str(wid), "-t", "png", str(path)],
                           check=False, capture_output=True, timeout=5)
            data = path.read_bytes() if path.exists() else b""
            path.unlink(missing_ok=True)
            if not data:
                return None
            img = load_cgimage(data)
        jpeg, iw, ih = encode_jpeg(img, max_side())
        return Frame(jpeg, Geometry(b["X"], b["Y"], b["Width"], b["Height"], iw, ih), app=owner)


# ---------------------------------------------------------------- audio in

class MicSource:
    """Async iterator of 16 kHz int16 chunks from the microphone."""

    def __init__(self, rate: int = 16000, device: int | str | None = None) -> None:
        self.rate, self.device = rate, device

    async def chunks(self) -> AsyncIterator[bytes]:
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        q: asyncio.Queue[bytes] = asyncio.Queue()

        def cb(indata, frames, t, status) -> None:  # noqa: ANN001
            loop.call_soon_threadsafe(q.put_nowait, bytes(indata))

        with sd.RawInputStream(samplerate=self.rate, channels=1, dtype="int16", device=self.device,
                               blocksize=self.rate * CHUNK_MS // 1000, callback=cb):
            while True:
                yield await q.get()


class FileAudio:
    """A 16 kHz mono WAV (or any soundfile format; resampled) streamed in CHUNK_MS chunks at `speed`× real time,
    then `tail_s` of silence so server-side voice detection sees the end of speech."""

    def __init__(self, path: str | Path, rate: int = 16000, speed: float = 1.0, tail_s: float = 1.2) -> None:
        import numpy as np
        import soundfile as sf

        from spacedive.live.protocol import resample

        data, sr = sf.read(str(path), dtype="int16", always_2d=True)
        pcm = np.ascontiguousarray(data[:, 0]).astype("<i2").tobytes()
        self.pcm = resample(pcm, sr, rate)
        self.rate, self.speed, self.tail_s = rate, speed, tail_s
        self.done_at: float | None = None

    async def chunks(self) -> AsyncIterator[bytes]:
        n = self.rate * CHUNK_MS // 1000 * 2
        step = CHUNK_MS / 1000 / self.speed
        for i in range(0, len(self.pcm), n):
            yield self.pcm[i:i + n]
            await asyncio.sleep(step)
        self.done_at = time.perf_counter()
        for _ in range(int(self.tail_s * 1000 / CHUNK_MS)):
            yield b"\x00" * n
            await asyncio.sleep(step)


# ---------------------------------------------------------------- audio out

class NullPlayer:
    def __init__(self) -> None:
        self.received = bytearray()
        self.clears = 0

    def feed(self, pcm: bytes, rate: int) -> None:
        self.received += pcm

    def clear(self) -> None:
        self.clears += 1

    def playing(self) -> bool:
        return False

    def close(self) -> None:
        pass


class SpeakerPlayer:
    """Plays 16-bit mono PCM as it arrives (sounddevice callback stream). clear() = stop at once."""

    def __init__(self, rate: int = 24000) -> None:
        import sounddevice as sd

        self.rate = rate
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.last_audio = 0.0
        self.stream = sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16", callback=self._cb,
                                         blocksize=rate // 50)
        self.stream.start()

    def _cb(self, outdata, frames, t, status) -> None:  # noqa: ANN001
        n = frames * 2
        with self.lock:
            chunk = bytes(self.buf[:n])
            del self.buf[:n]
        if chunk:
            self.last_audio = time.monotonic()
        outdata[:len(chunk)] = chunk
        if len(chunk) < n:
            outdata[len(chunk):] = b"\x00" * (n - len(chunk))

    def feed(self, pcm: bytes, rate: int) -> None:
        if rate != self.rate:
            from spacedive.live.protocol import resample

            pcm = resample(pcm, rate, self.rate)
        with self.lock:
            self.buf += pcm

    def clear(self) -> None:
        with self.lock:
            self.buf.clear()

    def playing(self) -> bool:
        with self.lock:
            queued = len(self.buf) > 0
        return queued or time.monotonic() - self.last_audio < 0.25

    def close(self) -> None:
        self.stream.stop()
        self.stream.close()
