"""One small interface for "a screen we can look at and act on": screenshot, click, drag, type, key.

Coordinates are the screen's own points (macOS: global display points; browser: CSS pixels of the
viewport). A `Shot` remembers which region it shows and maps its pixels back to those points, so
Retina screenshots (2 pixels per point) and cropped regions need no special care in the callers.

* `MacScreen`      the real Mac: screencapture + CGEvent (mouse down, smooth dragged moves, mouse up).
* `BrowserScreen`  a headless browser page through agent-browser (spacedive/evals/browser.py), for tests and web canvases.
* `FakeScreen`     an image plus a log of actions, for unit tests.
"""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)

import base64
import io
import math
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

Point = tuple[float, float]
Region = tuple[float, float, float, float]  # x, y, w, h in screen points

# Arrow keys and friends, by the names the canvas code uses.
KEY_NAMES = {
    "right": "right", "left": "left", "up": "up", "down": "down",
    "enter": "enter", "return": "enter", "space": "space", "tab": "tab", "escape": "escape", "esc": "escape",
    "backspace": "backspace", "delete": "backspace",
}


def _pil():
    try:
        from PIL import Image
    except ImportError as e:  # pillow comes with fastloop; say clearly if it is missing
        raise RuntimeError("Pillow is needed for canvas control (uv add pillow)") from e
    return Image


@dataclass
class Shot:
    """A screenshot plus the screen region it shows."""
    data: bytes
    region: Region
    _img: Any = field(default=None, repr=False)

    @classmethod
    def from_image(cls, img: Any, region: Region | None = None) -> "Shot":
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        s = cls(buf.getvalue(), region or (0.0, 0.0, float(img.width), float(img.height)))
        s._img = img.convert("RGB")
        return s

    @property
    def image(self) -> Any:
        if self._img is None:
            self._img = _pil().open(io.BytesIO(self.data)).convert("RGB")
        return self._img

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    @property
    def scale(self) -> tuple[float, float]:
        """Pixels per point (2.0 on Retina)."""
        w, h = self.size
        return w / self.region[2], h / self.region[3]

    def to_screen(self, px: float, py: float) -> Point:
        sx, sy = self.scale
        return self.region[0] + px / sx, self.region[1] + py / sy

    def to_px(self, x: float, y: float) -> Point:
        sx, sy = self.scale
        return (x - self.region[0]) * sx, (y - self.region[1]) * sy

    def box_to_screen(self, box: Sequence[float]) -> Region:
        """Pixel box (x0, y0, x1, y1) → screen region (x, y, w, h)."""
        x0, y0 = self.to_screen(box[0], box[1])
        x1, y1 = self.to_screen(box[2], box[3])
        return x0, y0, x1 - x0, y1 - y0

    def jpeg_b64(self, max_side: int = 1568, min_side: int = 280, box: Sequence[float] | None = None, quality: int = 88) -> str:
        """Base64 JPEG for a model, optionally a pixel crop, scaled to fit the model's size limits."""
        return jpeg_b64(self.image.crop(tuple(int(round(v)) for v in box)) if box else self.image, max_side, min_side, quality)


def jpeg_b64(img: Any, max_side: int = 1568, min_side: int = 280, quality: int = 88) -> str:
    img = img.convert("RGB")
    w, h = img.size
    k = 1.0
    if max(w, h) > max_side:
        k = max_side / max(w, h)
    if min(w, h) * k < min_side:
        k = min_side / min(w, h)
    if k != 1.0:
        img = img.resize((max(1, round(w * k)), max(1, round(h * k))), _pil().LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode()


def interpolate(path: Iterable[Point], step: float = 4.0) -> list[Point]:
    """Densify a polyline so no two points are more than `step` apart: smooth drags, no jumps an app could miss."""
    pts = [(float(x), float(y)) for x, y in path]
    if len(pts) < 2:
        return pts
    out = [pts[0]]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        d = math.hypot(x1 - x0, y1 - y0)
        n = max(1, math.ceil(d / max(step, 0.5)))
        out.extend((x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n) for i in range(1, n + 1))
    return out


class Screen:
    """Base: subclasses implement the five primitives. `run` does a list of steps (browsers batch them)."""
    name = "screen"

    def screenshot(self, region: Region | None = None) -> Shot:
        raise NotImplementedError

    def click(self, x: float, y: float) -> None:
        raise NotImplementedError

    def drag(self, path: Sequence[Point]) -> None:
        raise NotImplementedError

    def type(self, text: str) -> None:
        raise NotImplementedError

    def key(self, k: str, times: int = 1) -> None:
        raise NotImplementedError

    def mouse(self) -> Point | None:
        """Where the pointer is ("draw it here"), if the screen knows."""
        return None

    def find_control(self, pattern: str) -> Point | None:
        """The centre (screen points) of a labelled button whose name matches `pattern` (a regex), if the screen can
        read labels (the Mac's Accessibility tree). Exact beats looking; None = look at the pixels instead."""
        return None

    def bounds(self) -> Region:
        """The part of the screen we work in (the front window on a Mac, the viewport in a browser)."""
        shot = self.screenshot()
        return shot.region

    def run(self, steps: Sequence[tuple]) -> int:
        """Steps: ("click", x, y) | ("drag", path) | ("type", text) | ("key", name[, times]). Returns how many ran."""
        done = 0
        for s in steps:
            if _cancelled():
                break
            self._step(s)
            done += 1
        return done

    def _step(self, s: tuple) -> None:
        op = s[0]
        if op == "click":
            self.click(s[1], s[2])
        elif op == "drag":
            self.drag(s[1])
        elif op == "type":
            self.type(s[1])
        elif op == "key":
            self.key(s[1], s[2] if len(s) > 2 else 1)
        else:
            raise ValueError(f"unknown step {op!r}")

    def close(self) -> None:
        pass


def _cancelled() -> bool:
    try:
        from spacedive import control

        return control.cancelled()
    except Exception:  # noqa: BLE001
        return False


class FakeScreen(Screen):
    """An image plus a log. `on_step(screen, step)` may repaint the image (e.g. a fake sudoku that fills in).
    `ink` (a colour, default dark grey): a drag paints its path like a pen on a canvas; None = drags leave no mark
    (a selection tool)."""
    name = "fake"

    def __init__(self, image: Any, region: Region | None = None, on_step: Callable[["FakeScreen", tuple], None] | None = None,
                 pointer: Point | None = None, ink: tuple[int, int, int] | None = (40, 40, 40)) -> None:
        self.ink = ink
        self.img = image
        self.region = region or (0.0, 0.0, float(image.width), float(image.height))
        self.log: list[tuple] = []
        self.on_step = on_step
        self.pointer = pointer
        self.shots = 0

    def screenshot(self, region: Region | None = None) -> Shot:
        self.shots += 1
        shot = Shot.from_image(self.img, self.region)
        if region is None:
            return shot
        x0, y0 = shot.to_px(region[0], region[1])
        x1, y1 = shot.to_px(region[0] + region[2], region[1] + region[3])
        return Shot.from_image(self.img.crop((round(x0), round(y0), round(x1), round(y1))), region)

    def _record(self, step: tuple) -> None:
        self.log.append(step)
        if self.on_step:
            self.on_step(self, step)

    def click(self, x: float, y: float) -> None:
        self._record(("click", x, y))

    def drag(self, path: Sequence[Point]) -> None:
        if self.ink is not None and len(path) > 1:
            from PIL import ImageDraw

            sx, sy = self.img.width / self.region[2], self.img.height / self.region[3]
            pts = [((x - self.region[0]) * sx, (y - self.region[1]) * sy) for x, y in path]
            self.img = self.img.convert("RGB")
            ImageDraw.Draw(self.img).line(pts, fill=self.ink, width=3)
        self._record(("drag", [tuple(p) for p in path]))

    def type(self, text: str) -> None:
        self._record(("type", text))

    def key(self, k: str, times: int = 1) -> None:
        self._record(("key", k, times))

    def mouse(self) -> Point | None:
        return self.pointer


# ---------------------------------------------------------------- macOS

MAC_KEYCODES = {"right": 124, "left": 123, "down": 125, "up": 126, "enter": 36, "tab": 48, "space": 49, "escape": 53, "backspace": 51}
# Top-row digits (same keys on US, Swiss and German layouts). Games and puzzle apps often read the key code, not the character.
MAC_DIGITS = {"1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26, "8": 28, "9": 25, "0": 29}


def control_centre(actions: Sequence[dict], pattern: str) -> Point | None:
    """The first clickable control whose label matches `pattern`: its centre."""
    import re

    rx = re.compile(pattern, re.I)
    for a in actions:
        r = a.get("rect")
        if a.get("kind") == "click" and r and rx.search(str(a.get("label") or "")):
            return r["x"] + r["w"] / 2, r["y"] + r["h"] / 2
    return None


class MacScreen(Screen):
    """The real Mac. Input goes through CGEvent like the click loop (spacedive/see/desktop.py); every pointer move is
    marked as Spacedive's own, so the "you took over" watch does not stop the task. `poster` is the one place that
    touches Quartz; tests pass a recorder instead.

    Region: the front window (CGWindowList, read only) unless given."""
    name = "mac"

    def __init__(self, region: Region | None = None, *, poster: Callable[..., None] | None = None, drag_step: float = 3.0,
                 drag_pause: float = 0.004, capture: Callable[[Region | None], Shot] | None = None) -> None:
        self.region = region
        self.post = poster or _quartz_post
        self.drag_step = drag_step
        self.drag_pause = drag_pause
        self._capture = capture

    @classmethod
    def front(cls) -> "MacScreen":
        return cls(front_window_region())

    def find_control(self, pattern: str) -> Point | None:
        try:
            from spacedive.see.desktop import Desktop

            screen = Desktop(apps=[]).observe()
        except BaseException:  # noqa: BLE001  (no Accessibility permission raises SystemExit: then look instead)
            return None
        return control_centre(screen.get("actions") or [], pattern)

    def bounds(self) -> Region:
        return self.region or main_display_region()

    def screenshot(self, region: Region | None = None) -> Shot:
        region = region or self.bounds()
        if self._capture:
            return self._capture(region)
        from spacedive.see.screen import capture_allowed

        if not capture_allowed():
            raise PermissionError("Screen Recording is off for Spacedive")
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            path = Path(f.name)
        try:
            r = f"{region[0]:.0f},{region[1]:.0f},{region[2]:.0f},{region[3]:.0f}"
            subprocess.run(["screencapture", "-x", "-t", "png", "-R", r, str(path)], check=False, timeout=10)
            data = path.read_bytes() if path.exists() else b""
        finally:
            path.unlink(missing_ok=True)
        if len(data) < 200:
            raise RuntimeError("No screenshot: Spacedive needs Screen Recording permission (spacedive doctor --fix).")
        return Shot(data, region)

    def click(self, x: float, y: float) -> None:
        _own(x, y)
        self.post("move", x, y)
        time.sleep(0.01)
        self.post("down", x, y)
        time.sleep(0.01)
        self.post("up", x, y)

    def drag(self, path: Sequence[Point]) -> None:
        pts = interpolate(path, self.drag_step)
        if not pts:
            return
        x, y = pts[0]
        _own(x, y)
        self.post("move", x, y)
        time.sleep(0.02)
        self.post("down", x, y)
        time.sleep(0.02)
        for i, (x, y) in enumerate(pts[1:]):
            if i % 25 == 0 and _cancelled():
                break
            _own(x, y)  # the takeover watch must not mistake our own drag for the user's hand
            self.post("dragged", x, y)
            time.sleep(self.drag_pause)
        _own(x, y)
        self.post("up", x, y)
        time.sleep(0.02)

    def type(self, text: str) -> None:
        for ch in text:
            if ch in MAC_DIGITS:
                self.post("key", 0, 0, keycode=MAC_DIGITS[ch], text=ch)
            else:
                self.post("unicode", 0, 0, text=ch)
            time.sleep(0.008)

    def key(self, k: str, times: int = 1) -> None:
        name = KEY_NAMES.get(k.lower(), k.lower())
        if name not in MAC_KEYCODES:
            if len(k) == 1:
                for _ in range(times):
                    self.type(k)
                return
            raise ValueError(f"unknown key {k!r}")
        for _ in range(max(1, times)):
            self.post("key", 0, 0, keycode=MAC_KEYCODES[name])
            time.sleep(0.03)

    def mouse(self) -> Point | None:
        try:
            import Quartz

            p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
            return float(p.x), float(p.y)
        except Exception:  # noqa: BLE001
            return None


def _own(x: float, y: float) -> None:
    try:
        from spacedive import control

        control.autodo_moved(x, y)
    except Exception:  # noqa: BLE001
        pass


def _quartz_post(kind: str, x: float, y: float, *, keycode: int = 0, text: str = "") -> None:
    import Quartz

    if kind in ("move", "down", "up", "dragged"):
        t = {"move": Quartz.kCGEventMouseMoved, "down": Quartz.kCGEventLeftMouseDown, "up": Quartz.kCGEventLeftMouseUp,
             "dragged": Quartz.kCGEventLeftMouseDragged}[kind]
        ev = Quartz.CGEventCreateMouseEvent(None, t, (x, y), Quartz.kCGMouseButtonLeft)
        if kind in ("down", "up"):
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, 1)
        synth_post(ev, Q=Quartz)
    elif kind == "key":
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, keycode, down)
            if text:  # the character too, so apps that read characters get the same digit
                Quartz.CGEventKeyboardSetUnicodeString(ev, len(text), text)
            synth_post(ev, Q=Quartz)
            time.sleep(0.005)
    elif kind == "unicode":
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(ev, len(text), text)
            synth_post(ev, Q=Quartz)
    else:
        raise ValueError(kind)


def main_display_region() -> Region:
    import Quartz

    f = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return float(f.origin.x), float(f.origin.y), float(f.size.width), float(f.size.height)


def front_window_region(windows: list[dict[str, Any]] | None = None, front_pid: int | None = None) -> Region | None:
    """Bounds of the front app's largest normal window (CGWindowList: read only, needs no permission)."""
    try:
        if windows is None or front_pid is None:
            import Quartz
            from AppKit import NSWorkspace

            front_pid = int(NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier())
            windows = list(Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                                                             Quartz.kCGNullWindowID) or [])
    except Exception:  # noqa: BLE001
        return None
    best: Region | None = None
    for w in windows:
        if int(w.get("kCGWindowOwnerPID", -1)) != front_pid or int(w.get("kCGWindowLayer", 1)) != 0:
            continue
        b = w.get("kCGWindowBounds") or {}
        r = (float(b.get("X", 0)), float(b.get("Y", 0)), float(b.get("Width", 0)), float(b.get("Height", 0)))
        if r[2] < 120 or r[3] < 120:
            continue
        if best is None or r[2] * r[3] > best[2] * best[3]:
            best = r
    return best
