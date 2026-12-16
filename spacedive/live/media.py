"""Frames in, audio in, audio out.

- WindowFrames: what the front app shows: its front window plus its menus, popovers, sheets and dialogs (every
  on-screen window of the app at any layer that is not another document window), grabbed with Quartz
  CGWindowListCreateImage (fallback `screencapture -l` / `-R`), scaled so the long side is
  ≤ SPACEDIVE_LIVE_MAX_SIDE (default 1024) and encoded as JPEG with ImageIO.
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from spacedive.live.tools import Geometry

CHUNK_MS = 40


THUMB_W = 160  # grey thumbnail width for "did the picture change?"


@dataclass
class Frame:
    jpeg: bytes
    geometry: Geometry
    app: str = ""
    small: Any = field(default=None, repr=False, compare=False)  # grey thumbnail (numpy uint8), made on first use

    @property
    def digest(self) -> str:
        return hashlib.sha1(self.jpeg).hexdigest()

    def thumb(self) -> Any:
        if self.small is None:
            try:
                self.small = thumbnail(load_cgimage(self.jpeg))
            except Exception:  # noqa: BLE001
                import numpy as np

                self.small = np.frombuffer(hashlib.sha1(self.jpeg).digest(), dtype=np.uint8).copy()
        return self.small


def thumbnail(img: Any, width: int = THUMB_W) -> Any:
    """CGImage → small grey picture (numpy uint8, about `width` wide). Pure Quartz drawing, no screen access."""
    import numpy as np
    import Quartz  # type: ignore

    w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    tw = max(1, min(width, w))
    th = max(1, round(h * tw / max(1, w)))
    cs = Quartz.CGColorSpaceCreateDeviceGray()
    ctx = Quartz.CGBitmapContextCreate(None, tw, th, 8, tw, cs, Quartz.kCGImageAlphaNone)
    Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationMedium)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, tw, th), img)
    out = Quartz.CGBitmapContextCreateImage(ctx)
    raw = bytes(Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(out)))
    row = Quartz.CGImageGetBytesPerRow(out)
    return np.frombuffer(raw, dtype=np.uint8)[: row * th].reshape(th, row)[:, :tw].copy()


def thumbs_differ(a: Any, b: Any, *, strict: bool = False, level: int = 24, share: float = 0.001) -> bool:
    """Two grey thumbnails differ visibly. A blinking caret or a clock digit moves a cell or two: not a change.
    strict (right after an action): any cell that changed counts."""
    import numpy as np

    if a is None or b is None or a.shape != b.shape:
        return True
    moved = int(np.count_nonzero(np.abs(a.astype(np.int16) - b.astype(np.int16)) > level))
    return moved >= (1 if strict else max(3, int(a.size * share)))


class Look:
    """A frame's grey thumbnail as a screen mark (spacedive/act/effect.py compares marks): equal unless a cell changed
    visibly, so JPEG noise from the same picture is not a change."""

    def __init__(self, small: Any) -> None:
        self.small = small

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Look) and not thumbs_differ(self.small, other.small, strict=True)

    __hash__ = None  # type: ignore[assignment]


def look(frame: Frame | None) -> Look | None:
    return None if frame is None else Look(frame.thumb())


def looks_changed(prev: Frame, now: Frame, *, strict: bool = False) -> bool:
    if prev.jpeg == now.jpeg:
        return False
    return thumbs_differ(prev.thumb(), now.thumb(), strict=strict)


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


def app_region(windows: list[dict[str, Any]], pid: int) -> tuple[list[int], dict[str, float], str] | None:
    """What the app `pid` shows on top, from a front-to-back window list (CGWindowListCopyWindowInfo rows):
    its front normal window (layer 0) plus its menus, popovers, panels and dialogs (other layers, and layer-0 windows
    that overlap the front one, like sheets). → (window ids front to back, union rect in points, owner name)."""
    mine = []
    for w in windows:
        if int(w.get("kCGWindowOwnerPID", -1)) != pid or float(w.get("kCGWindowAlpha", 1) or 0) <= 0:
            continue
        b = w.get("kCGWindowBounds") or {}
        r = {k: float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height")}
        if r["Width"] < 4 or r["Height"] < 4:
            continue
        mine.append((w, r, int(w.get("kCGWindowLayer", 0))))
    front = next(((w, r) for w, r, layer in mine if layer == 0 and r["Width"] >= 50 and r["Height"] >= 50), None)
    if front is None:
        return None

    def touches(a: dict[str, float], b: dict[str, float]) -> bool:
        return (a["X"] < b["X"] + b["Width"] and b["X"] < a["X"] + a["Width"]
                and a["Y"] < b["Y"] + b["Height"] and b["Y"] < a["Y"] + a["Height"])

    fw, fr = front
    ids, rects = [], []
    for w, r, layer in mine:
        if w is fw or layer != 0 or touches(r, fr):
            ids.append(int(w["kCGWindowNumber"]))
            rects.append(r)
    x0, y0 = min(r["X"] for r in rects), min(r["Y"] for r in rects)
    x1 = max(r["X"] + r["Width"] for r in rects)
    y1 = max(r["Y"] + r["Height"] for r in rects)
    return ids, {"X": x0, "Y": y0, "Width": x1 - x0, "Height": y1 - y0}, str(fw.get("kCGWindowOwnerName", ""))


def front_window() -> tuple[list[int], int, dict[str, float], str] | None:
    """(window ids, pid, union bounds in points, owner name) of what the frontmost app shows (see app_region)."""
    import Quartz  # type: ignore

    from spacedive.act import actions

    pid = actions.frontmost_pid()
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    found = app_region(list(Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []), pid)
    if not found:
        return None
    ids, bounds, owner = found
    return ids, pid, bounds, owner


class WindowFrames:
    """What the front app shows (front window + its menus, popovers, dialogs), live. Needs Screen Recording
    permission for the app running Spacedive, and never grabs without it. `held` is True while the last grab was
    withheld because a password field could not be hidden (spacedive/see/mask.py)."""

    held = False

    def grab(self) -> Frame | None:
        import Quartz  # type: ignore

        found = front_window()
        if not found:
            return None
        ids, _pid, b, owner = found
        from spacedive.see.screen import capture_allowed

        if not capture_allowed():  # no Screen Recording: never grab the window (macOS would ask again)
            return None
        img = None
        rect = Quartz.CGRectMake(b["X"], b["Y"], b["Width"], b["Height"])
        style = Quartz.kCGWindowImageBoundsIgnoreFraming | Quartz.kCGWindowImageNominalResolution
        try:
            if len(ids) == 1:
                img = Quartz.CGWindowListCreateImage(Quartz.CGRectNull, Quartz.kCGWindowListOptionIncludingWindow,
                                                     ids[0], style)
            else:  # the app's top window (a menu, a popover) and what shows below it, cut to the app's area
                img = Quartz.CGWindowListCreateImage(
                    rect, Quartz.kCGWindowListOptionOnScreenBelowWindow | Quartz.kCGWindowListOptionIncludingWindow
                    | Quartz.kCGWindowListExcludeDesktopElements, ids[0], style)
        except Exception:  # noqa: BLE001  (removed from newer SDKs: use screencapture)
            img = None
        if img is None:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
                path = Path(f.name)
            area = ",".join(str(round(v)) for v in (b["X"], b["Y"], b["Width"], b["Height"]))
            where = ["-l", str(ids[0])] if len(ids) == 1 else ["-R", area]
            subprocess.run(["screencapture", "-x", "-o", *where, "-t", "png", str(path)],
                           check=False, capture_output=True, timeout=5)
            data = path.read_bytes() if path.exists() else b""
            path.unlink(missing_ok=True)
            if not data:
                return None
            img = load_cgimage(data)
        from spacedive.see import mask

        try:  # password fields are blacked out before the frame is encoded
            img = mask.guard(img, {"x": b["X"], "y": b["Y"], "w": b["Width"], "h": b["Height"]}, _pid)
        except mask.Held:
            self.held = True  # no frame while a password field cannot be hidden; the session sends nothing stale
            return None
        self.held = False
        jpeg, iw, ih = encode_jpeg(img, max_side())
        try:
            small = thumbnail(img)
        except Exception:  # noqa: BLE001
            small = None
        return Frame(jpeg, Geometry(b["X"], b["Y"], b["Width"], b["Height"], iw, ih), app=owner, small=small)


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
