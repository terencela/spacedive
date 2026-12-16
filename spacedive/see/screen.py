"""Cheap pixels of the front window, kept in memory for one task.

* ``capture_front()`` grabs only the frontmost app's frontmost window, with any menu, popup, dropdown list or tooltip
  floating over it (``capture_list``; never our own windows), at nominal resolution
  (1 pixel = 1 screen point, not retina), with ``CGWindowListCreateImage``; ScreenCaptureKit's
  single-frame screenshot is the fallback where that call is gone. Nothing is written to disk.
* ``CACHE.prime()`` runs at talk-key down in a background thread: capture + on-device reading are
  ready before the user stops speaking. ``CACHE.invalidate()`` after every action, so the next look
  re-captures only the window. ``CACHE.clear()`` when the task ends: no pixels are kept afterwards.
* Never asks for Screen Recording: without it (``CGPreflightScreenCaptureAccess`` false) nothing
  is captured and the Accessibility tree alone decides.

``SPACEDIVE_NO_CAPTURE=1`` turns every capture off (the test suite sets it: tests use fixtures only).
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import Quartz  # type: ignore

MAX_AGE_S = 20.0          # a key-down capture is reused while the user talks; older ones are dropped
FALLBACK_SIDE = 1280      # long side of the JPEG for the cloud fallback
FALLBACK_QUALITY = 0.7


@dataclass
class Frame:
    """One window capture. `bounds` are screen points (top-left origin); the image covers exactly them."""

    image: Any                          # CGImage
    bounds: dict[str, float]            # {"x","y","w","h"} in screen points
    pid: int = 0
    window_id: int = 0
    app: str = ""
    title: str = ""
    captured_at: float = field(default_factory=time.monotonic)
    capture_ms: int = 0
    cache: dict[str, Any] = field(default_factory=dict)   # on-device reading, pixel array (per frame, memory only)

    @property
    def size(self) -> tuple[int, int]:
        return int(Quartz.CGImageGetWidth(self.image)), int(Quartz.CGImageGetHeight(self.image))

    def to_screen(self, fx: float, fy: float) -> tuple[float, float]:
        """Fractions of the image → global screen points."""
        b = self.bounds
        return b["x"] + fx * b["w"], b["y"] + fy * b["h"]


def capture_allowed() -> bool:
    if (os.environ.get("SPACEDIVE_NO_CAPTURE") or "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    try:
        return bool(Quartz.CGPreflightScreenCaptureAccess())   # read-only: never prompts
    except Exception:  # noqa: BLE001
        return False


def front_window(pid: int | None = None) -> dict[str, Any] | None:
    """The frontmost normal, visible window of `pid` (default: the frontmost app). Window list is front-to-back."""
    if pid is None:
        from spacedive.act import actions

        pid = actions.frontmost_pid()
    if not pid:
        return None
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        if int(w.get("kCGWindowOwnerPID", 0)) != pid or int(w.get("kCGWindowLayer", 1)) != 0:
            continue
        if float(w.get("kCGWindowAlpha", 1.0)) <= 0.01:
            continue  # an invisible window some apps keep in front: its picture would be blank
        b = w.get("kCGWindowBounds") or {}
        if float(b.get("Width", 0)) < 50 or float(b.get("Height", 0)) < 50:
            continue
        return {"window_id": int(w["kCGWindowNumber"]), "pid": pid, "app": str(w.get("kCGWindowOwnerName") or ""),
                "title": str(w.get("kCGWindowName") or ""),
                "bounds": {"x": float(b["X"]), "y": float(b["Y"]), "w": float(b["Width"]), "h": float(b["Height"])}}
    return None


def _cg_window_image(window_id: int) -> Any:
    fn = getattr(Quartz, "CGWindowListCreateImage", None)
    if fn is None:
        return None
    return fn(Quartz.CGRectNull, Quartz.kCGWindowListOptionIncludingWindow, window_id,
              Quartz.kCGWindowImageBoundsIgnoreFraming | Quartz.kCGWindowImageNominalResolution)


# Window layers that float over an app's window and belong in its picture: floating panels and palettes (1-19),
# menus, popups and dropdown lists (101), tooltips and help tags (up to 500). Not the Dock, menu bar, notification
# banners (20-100), the screen saver, the cursor or assistive overlays (1000 and up).
FLOAT_LAYERS = (range(1, 20), range(101, 501))
SYSTEM_OWNERS = {"window server", "dock", "systemuiserver", "control center", "notification center"}
OWN_NAMES = ("spacedive", "jev")  # our app, its voice helper and its pointer overlay


def _overlaps(a: dict[str, float], b: dict[str, float]) -> bool:
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def own_pids(infos: list[dict[str, Any]], me: int | None = None) -> set[int]:
    """Our own processes among the window owners (this process, and any owner named like our app)."""
    pids = {int(me if me is not None else os.getpid())}
    for w in infos:
        if any(n in str(w.get("kCGWindowOwnerName") or "").lower() for n in OWN_NAMES):
            pids.add(int(w.get("kCGWindowOwnerPID", 0)))
    return pids


def capture_list(target: dict[str, Any], infos: list[dict[str, Any]], own: set[int]) -> list[int]:
    """The windows to capture for `target` (front_window's dict): the windows in front of it that float over it and
    overlap it (menus, popups, dropdown lists, tooltips; any process but ours and the system's), front to back,
    then the target window itself. `infos` is CGWindowListCopyWindowInfo, front to back."""
    out: list[int] = []
    for w in infos:
        wid = int(w.get("kCGWindowNumber", 0))
        if wid == target["window_id"]:
            break
        layer = int(w.get("kCGWindowLayer", 0))
        if not any(layer in r for r in FLOAT_LAYERS) or int(w.get("kCGWindowOwnerPID", 0)) in own:
            continue
        if str(w.get("kCGWindowOwnerName") or "").lower() in SYSTEM_OWNERS or float(w.get("kCGWindowAlpha", 1.0)) <= 0:
            continue
        b = w.get("kCGWindowBounds") or {}
        box = {"x": float(b.get("X", 0)), "y": float(b.get("Y", 0)), "w": float(b.get("Width", 0)), "h": float(b.get("Height", 0))}
        if box["w"] > 0 and box["h"] > 0 and _overlaps(box, target["bounds"]):
            out.append(wid)
    return [*out, target["window_id"]]


def _cg_windows_image(ids: list[int], bounds: dict[str, float]) -> Any:
    """The windows in `ids` composited over each other, cut to `bounds` (the target window: same frame as before)."""
    fn = getattr(Quartz, "CGWindowListCreateImageFromArray", None)
    if fn is None:
        return None
    try:
        rect = Quartz.CGRectMake(bounds["x"], bounds["y"], bounds["w"], bounds["h"])
        return fn(rect, ids, Quartz.kCGWindowImageBoundsIgnoreFraming | Quartz.kCGWindowImageNominalResolution)
    except Exception:  # noqa: BLE001  (the single-window capture below still works)
        return None


def _sck_window_image(window_id: int, bounds: dict[str, float], timeout: float = 1.0) -> Any:
    """ScreenCaptureKit single frame of one window (macOS 14+). Used only when the CG call returns nothing."""
    try:
        import ScreenCaptureKit as SCK  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    box: dict[str, Any] = {}
    done = threading.Event()

    def got_content(content: Any, error: Any) -> None:
        win = next((w for w in (content.windows() if content else []) if int(w.windowID()) == window_id), None)
        if win is None:
            done.set()
            return
        flt = SCK.SCContentFilter.alloc().initWithDesktopIndependentWindow_(win)
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(int(bounds["w"]))
        cfg.setHeight_(int(bounds["h"]))
        cfg.setShowsCursor_(False)

        def got_image(image: Any, err: Any) -> None:
            box["image"] = image
            done.set()

        SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(flt, cfg, got_image)

    SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(True, True, got_content)
    done.wait(timeout)
    return box.get("image")


def capture_front(pid: int | None = None) -> Frame | None:
    """Capture the front window (memory only), password fields blacked out. None without permission or window, or
    while a password field cannot be hidden."""
    if not capture_allowed():
        return None
    win = front_window(pid)
    if win is None:
        return None
    t0 = time.perf_counter()
    image = None
    try:
        infos = list(Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or [])
        ids = capture_list(win, infos, own_pids(infos))
    except Exception:  # noqa: BLE001
        ids = [win["window_id"]]
    if len(ids) > 1:  # something floats over the window (an open menu, a popup): capture it with the window
        image = _cg_windows_image(ids, win["bounds"])
    image = image or _cg_window_image(win["window_id"]) or _sck_window_image(win["window_id"], win["bounds"])
    if image is None or Quartz.CGImageGetWidth(image) < 20:
        return None
    from spacedive.see import mask

    try:  # password fields are blacked out before anything reads or sends the picture
        image = mask.guard(image, win["bounds"], win["pid"])
    except mask.Held:
        return None  # a password field cannot be hidden: no picture (spacedive/see/mask.py)
    return Frame(image=image, bounds=win["bounds"], pid=win["pid"], window_id=win["window_id"], app=win["app"],
                 title=win["title"], capture_ms=round((time.perf_counter() - t0) * 1000))


# ------------------------------------------------------------------ image helpers (no disk, no PIL)


def load_image(path: str) -> Any:
    """CGImage from a file (fixtures and the timing harness only)."""
    from Foundation import NSData  # type: ignore

    data = NSData.dataWithContentsOfFile_(str(path))
    src = Quartz.CGImageSourceCreateWithData(data, None)
    return Quartz.CGImageSourceCreateImageAtIndex(src, 0, None) if src is not None else None


def image_from_bytes(data: bytes) -> Any:
    """CGImage from PNG/JPEG bytes in memory (a canvas Screen's screenshot)."""
    from Foundation import NSData  # type: ignore

    src = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(data, len(data)), None)
    return Quartz.CGImageSourceCreateImageAtIndex(src, 0, None) if src is not None else None


def frame_from_file(path: str, origin: tuple[float, float] = (0.0, 0.0), **kw: Any) -> Frame:
    """A Frame from a fixture image, as if the window sat at `origin` with 1 px = 1 point."""
    image = load_image(path)
    w, h = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
    return Frame(image=image, bounds={"x": origin[0], "y": origin[1], "w": float(w), "h": float(h)}, **kw)


def rgba(image: Any, scale: float = 1.0) -> tuple[bytes, int, int]:
    """Draw the image into a known RGBA8 bitmap (optionally scaled). Returns (bytes, width, height)."""
    w = max(1, int(Quartz.CGImageGetWidth(image) * scale))
    h = max(1, int(Quartz.CGImageGetHeight(image) * scale))
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(None, w, h, 8, w * 4, cs, Quartz.kCGImageAlphaPremultipliedLast)
    Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationMedium)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, w, h), image)
    out = Quartz.CGBitmapContextCreateImage(ctx)
    data = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(out))
    return bytes(data), w, h


def pixels(frame: Frame) -> Any:
    """numpy (h, w, 3) uint8 of the frame, cached on the frame."""
    if "pixels" not in frame.cache:
        import numpy as np

        raw, w, h = rgba(frame.image)
        frame.cache["pixels"] = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)[:, :, :3]
    return frame.cache["pixels"]


def crop(image: Any, box: dict[str, float]) -> Any:
    """Crop to a box in fractions {left, top, right, bottom}."""
    w, h = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
    rect = Quartz.CGRectMake(box["left"] * w, box["top"] * h, (box["right"] - box["left"]) * w, (box["bottom"] - box["top"]) * h)
    return Quartz.CGImageCreateWithImageInRect(image, rect)


def jpeg_b64(image: Any, max_side: int = FALLBACK_SIDE, quality: float = FALLBACK_QUALITY) -> str:
    """Downscaled JPEG as base64, encoded in memory with ImageIO."""
    import base64

    from Foundation import NSMutableData  # type: ignore

    w, h = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
    scale = min(1.0, max_side / max(w, h))
    if scale < 1.0:
        raw, sw, sh = rgba(image, scale)
        provider = Quartz.CGDataProviderCreateWithData(None, raw, len(raw), None)
        image = Quartz.CGImageCreate(sw, sh, 8, 32, sw * 4, Quartz.CGColorSpaceCreateDeviceRGB(),
                                     Quartz.kCGImageAlphaPremultipliedLast, provider, None, False, Quartz.kCGRenderingIntentDefault)
    data = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
    Quartz.CGImageDestinationAddImage(dest, image, {Quartz.kCGImageDestinationLossyCompressionQuality: quality})
    Quartz.CGImageDestinationFinalize(dest)
    return base64.b64encode(bytes(data)).decode()


# ------------------------------------------------------------------ the cache


class FrameCache:
    """The latest front-window frame and its on-device reading. Memory only; one per process."""

    def __init__(self, capture: Callable[[int | None], Frame | None] = capture_front) -> None:
        self.capture = capture
        self._lock = threading.Lock()
        self._frame: Frame | None = None
        self._pending: threading.Thread | None = None
        self.on_frame: Callable[[Frame], None] | None = None     # e.g. run on-device reading right after capture

    def prime(self) -> None:
        """Talk key went down: capture (and read) in the background, ready before the user stops speaking."""
        from spacedive.brain import multimodal

        if multimodal.mode() == "off" or not capture_allowed():
            return

        def work() -> None:
            try:
                frame = self.capture(None)
                if frame is not None:
                    multimodal.read(frame)        # on-device text reading, cached on the frame
                    with self._lock:
                        self._frame = frame
            except Exception as e:  # noqa: BLE001  (a missing frame only means: the AX tree decides alone)
                print(f"  · vision prime failed: {e}", flush=True)

        t = threading.Thread(target=work, daemon=True, name="spacedive-capture")
        with self._lock:
            self._pending = t
        t.start()

    def get(self, pid: int | None, wait_s: float = 0.3) -> Frame | None:
        """The frame of this app's front window: the primed one if still current, else a fresh capture."""
        with self._lock:
            pending = self._pending
        if pending is not None and pending.is_alive():
            pending.join(wait_s)
        with self._lock:
            frame = self._frame
        if frame is not None and pid and frame.pid == pid and time.monotonic() - frame.captured_at < MAX_AGE_S:
            win = front_window(pid) if capture_allowed() else None
            if win is None or (win["window_id"] == frame.window_id and win["bounds"] == frame.bounds):
                return frame
        frame = self.capture(pid)
        with self._lock:
            self._frame = frame
        return frame

    def put(self, frame: Frame | None) -> None:
        with self._lock:
            self._frame = frame

    def invalidate(self) -> None:
        """An action ran: the next look re-captures the window."""
        with self._lock:
            self._frame = None

    def clear(self) -> None:
        """The task ended: drop every pixel."""
        with self._lock:
            self._frame = None
            self._pending = None


CACHE = FrameCache()


def prime() -> None:
    CACHE.prime()
