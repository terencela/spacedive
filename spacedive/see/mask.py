"""Password fields are blacked out in every picture before it is encoded and sent.

`secure_rects(pid)` lists the password fields of the app `pid` in screen points: the focused element when it is a
password field (in a browser, the page's own focused element: see `focused_field`), plus a short cached scan of
the app's focused window. It returns None when a field cannot be
hidden: Accessibility is off, or the focused element is a password field whose frame cannot be read. Then no
picture may leave: `guard` raises `Held`, the live stream skips the frame, the desktop agent waits (at most
`HOLD_MAX_S`) and then stops with `HELD_REASON`.

`apply(image, rects, bounds)` paints each rect black in a CGImage that covers `bounds` (screen points, top-left
origin). `mask_jpeg` / `mask_file` do the same for JPEG bytes or a JPEG file on disk.
"""
from __future__ import annotations

import math
import threading
import time
from pathlib import Path
from typing import Any, Callable

SECURE_ROLE = "AXSecureTextField"
AX_TIMEOUT_S = 0.25
SCAN_TTL_S = 0.5
SCAN_MAX_NODES = 1500
SCAN_BUDGET_S = 0.3
PAD_PX = 2
HOLD_MAX_S = 30.0
HOLD_POLL_S = 0.1
HELD_REASON = "Stopped: the screen can't be sent while a password field can't be hidden."
HELD_SHORT = "a password field on screen can't be hidden"

Rect = dict[str, float]


class Held(RuntimeError):
    """No picture may be sent now: a password field is on screen and cannot be hidden."""

    def __init__(self, reason: str = HELD_SHORT) -> None:
        super().__init__(reason)


# ------------------------------------------------------------------ reading the fields (Accessibility)


def _trusted() -> bool:
    try:
        from ApplicationServices import AXIsProcessTrusted  # type: ignore

        return bool(AXIsProcessTrusted())  # read-only: never prompts
    except Exception:  # noqa: BLE001
        return False


def _value(v: Any, kind: str) -> tuple[float, float] | None:
    if v is None or type(v).__name__ != "AXValueRef":
        return None
    try:
        import ApplicationServices as AS  # type: ignore

        if kind == "point":
            ok, p = AS.AXValueGetValue(v, AS.kAXValueCGPointType, None)
            return (float(p.x), float(p.y)) if ok else None
        ok, s = AS.AXValueGetValue(v, AS.kAXValueCGSizeType, None)
        return (float(s.width), float(s.height)) if ok else None
    except Exception:  # noqa: BLE001
        return None


def rect_of(pos: tuple[float, float] | None, size: tuple[float, float] | None) -> Rect | None:
    """A usable frame in screen points, or None when it is missing, not finite or empty."""
    if pos is None or size is None:
        return None
    vals = (*pos, *size)
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals) or size[0] <= 0 or size[1] <= 0:
        return None
    return {"x": float(pos[0]), "y": float(pos[1]), "w": float(size[0]), "h": float(size[1])}


def _attrs(el: Any, names: list[str]) -> list[Any]:
    import ApplicationServices as AS  # type: ignore

    try:
        err, vals = AS.AXUIElementCopyMultipleAttributeValues(el, names, 0, None)
    except Exception:  # noqa: BLE001
        return [None] * len(names)
    if err != 0 or vals is None:
        return [None] * len(names)
    return list(vals)


def _is_secure(role: Any, subrole: Any) -> bool:
    return str(role or "") == SECURE_ROLE or str(subrole or "") == SECURE_ROLE


FRAME = ["AXRole", "AXSubrole", "AXPosition", "AXSize"]
WEB_AREA = "AXWebArea"
# What browsers may say about an <input type=password> besides the subrole. Read in the same call; absent is fine.
DOM_TYPE_ATTRS = ("AXDOMInputType", "AXInputType")
SECURE_DESCRIPTIONS = ("secure text field", "password field", "sicheres textfeld", "passwortfeld")
WEB_DEPTH = 4      # nested frames (iframes) asked in turn
PARENT_STEPS = 3   # the focus may sit in a part of the field (its text run)
AX_NO_VALUE = (-25212, -25205)  # kAXErrorNoValue, kAXErrorAttributeUnsupported: simply not there


class ReadFailed(Exception):
    """An Accessibility read failed (a timeout or an error, not merely "no value")."""


class LiveAX:
    """The few Accessibility reads the focus check needs, on real AXUIElements. Each read has the short timeout."""

    def get(self, el: Any, name: str) -> Any:
        import ApplicationServices as AS  # type: ignore

        AS.AXUIElementSetMessagingTimeout(el, AX_TIMEOUT_S)
        err, v = AS.AXUIElementCopyAttributeValue(el, name, None)
        if err == 0:
            return v
        if err in AX_NO_VALUE:
            return None
        raise ReadFailed(name)

    def kind(self, el: Any) -> dict[str, Any]:
        vals = [v if isinstance(v, str) else None  # a missing attribute comes back as an error value
                for v in _attrs(el, ["AXRole", "AXSubrole", "AXRoleDescription", *DOM_TYPE_ATTRS])]
        role, sub, desc, *dom = vals
        return {"role": role, "subrole": sub, "description": desc, "dom_type": next((d for d in dom if d), None)}

    def frame(self, el: Any) -> Rect | None:
        _r, _s, pos, size = _attrs(el, FRAME)
        return rect_of(_value(pos, "point"), _value(size, "size"))

    def child_count(self, el: Any) -> int:
        import ApplicationServices as AS  # type: ignore

        err, n = AS.AXUIElementGetAttributeValueCount(el, "AXChildren", None)
        if err == 0:
            return int(n or 0)
        if err in AX_NO_VALUE:
            return 0
        raise ReadFailed("AXChildren")

    def same(self, a: Any, b: Any) -> bool:
        return a == b


def is_password(k: dict[str, Any]) -> bool:
    """A password field by its role or subrole, the page's input type, or how the browser describes it."""
    if _is_secure(k.get("role"), k.get("subrole")):
        return True
    if str(k.get("dom_type") or "").strip().lower() == "password":
        return True
    return str(k.get("description") or "").strip().lower() in SECURE_DESCRIPTIONS


def secure_input_on() -> bool:
    """Some process is taking a password right now (macOS Secure Input; browsers turn it on in a password field).
    Read only, no prompt."""
    try:
        import ctypes

        carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        carbon.IsSecureEventInputEnabled.restype = ctypes.c_bool
        return bool(carbon.IsSecureEventInputEnabled())
    except Exception:  # noqa: BLE001
        return False


def focused_field(el: Any, ax: Any, secure_input: Callable[[], bool] = secure_input_on,
                  hidden_page: Callable[[], Any] | None = None) -> tuple[bool, Rect | None]:
    """(a password field has the keyboard focus, its frame or None) for the app's focused element `el`.

    A browser may name the whole page (AXWebArea) as focused. Then the page is asked for its own focused element,
    frame by frame (at most WEB_DEPTH), and that element or one of its PARENT_STEPS parents counts when it is a
    password field. Fails closed: a read that fails on the way counts as a password field whose place is unknown
    (no picture leaves). A page that shows nothing to Accessibility counts so only while Secure Input is on."""
    try:
        k = ax.kind(el)
        if is_password(k):
            return True, ax.frame(el)
        if str(k.get("role") or "") != WEB_AREA:
            return False, None
        area = el
        for _ in range(WEB_DEPTH):
            if ax.child_count(area) == 0:  # the page's content is not exposed (yet): ask the app to build it
                if hidden_page is not None:
                    try:
                        hidden_page()
                    except Exception:  # noqa: BLE001
                        pass
                return (True, None) if secure_input() else (False, None)
            inner = ax.get(area, "AXFocusedUIElement")
            if inner is None or ax.same(inner, area):
                return False, None  # the page itself has the focus, no field
            ik = ax.kind(inner)
            if str(ik.get("role") or "") == WEB_AREA:
                area = inner  # a frame's page: ask it in turn
                continue
            cur, cur_k = inner, ik
            for _ in range(PARENT_STEPS + 1):
                if is_password(cur_k):
                    return True, ax.frame(cur)
                up = ax.get(cur, "AXParent")
                if up is None:
                    break
                cur, cur_k = up, ax.kind(up)
                if str(cur_k.get("role") or "") == WEB_AREA:
                    break
            return False, None
        return True, None  # frames nested deeper than we ask: cannot tell
    except ReadFailed:
        return True, None


def _focused(pid: int) -> tuple[bool, Rect | None]:
    """(the focused element is a password field, its frame or None)."""
    import ApplicationServices as AS  # type: ignore

    app = AS.AXUIElementCreateApplication(pid)
    AS.AXUIElementSetMessagingTimeout(app, AX_TIMEOUT_S)
    from spacedive.see import ax_enable

    ax_enable.enable(pid)  # a Chromium browser or Electron app shows its page to Accessibility only when asked
    err, el = AS.AXUIElementCopyAttributeValue(app, "AXFocusedUIElement", None)
    if err != 0 or el is None:
        return False, None
    AS.AXUIElementSetMessagingTimeout(el, AX_TIMEOUT_S)
    return focused_field(el, LiveAX(), hidden_page=lambda: ax_enable.enable(pid, force=True))


def _scan(pid: int) -> list[Rect]:
    """Password fields in the app's focused window: breadth first, at most SCAN_MAX_NODES nodes and SCAN_BUDGET_S."""
    import ApplicationServices as AS  # type: ignore

    app = AS.AXUIElementCreateApplication(pid)
    AS.AXUIElementSetMessagingTimeout(app, AX_TIMEOUT_S)
    err, win = AS.AXUIElementCopyAttributeValue(app, "AXFocusedWindow", None)
    if err != 0 or win is None:
        return []
    deadline = time.perf_counter() + SCAN_BUDGET_S
    queue, seen, found = [win], 0, []
    while queue and seen < SCAN_MAX_NODES and time.perf_counter() < deadline:
        el = queue.pop(0)
        seen += 1
        AS.AXUIElementSetMessagingTimeout(el, AX_TIMEOUT_S)
        role, sub, pos, size, kids = _attrs(el, [*FRAME, "AXChildren"])
        if _is_secure(role, sub):
            r = rect_of(_value(pos, "point"), _value(size, "size"))
            if r is not None:
                found.append(r)
        if kids is not None and type(kids).__name__ != "AXValueRef" and not isinstance(kids, (str, bytes)):
            try:
                queue.extend(list(kids)[:SCAN_MAX_NODES])
            except TypeError:
                pass
    return found


_lock = threading.Lock()
_cache: dict[int, tuple[float, list[Rect]]] = {}


def _scanned(pid: int) -> list[Rect]:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(pid)
        if hit and now - hit[0] < SCAN_TTL_S:
            return list(hit[1])
    try:
        rects = _scan(pid)
    except Exception:  # noqa: BLE001
        rects = []
    with _lock:
        _cache.clear()
        _cache[pid] = (now, rects)
    return list(rects)


def secure_rects(pid: int | None = None) -> list[Rect] | None:
    """Password-field frames of app `pid` (default: the frontmost app), screen points; None = cannot be hidden."""
    if not _trusted():
        return None
    if pid is None:
        from spacedive.act import actions

        pid = actions.frontmost_pid()
    if not pid or pid <= 0:
        return []
    try:
        secure, frame = _focused(int(pid))
    except Exception:  # noqa: BLE001
        secure, frame = False, None
    if secure and frame is None:
        return None  # typing into a password field whose place is unknown: nothing may be sent
    rects = _scanned(int(pid))
    if frame is not None and frame not in rects:
        rects.append(frame)
    return rects


# ------------------------------------------------------------------ painting


def pixel_rects(rects: list[Rect], bounds: Rect, width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Screen-point rects → (left, top, right, bottom) pixel boxes in an image of width×height covering `bounds`,
    padded by PAD_PX, clipped to the image; boxes outside it are dropped."""
    bw, bh = float(bounds.get("w") or 0), float(bounds.get("h") or 0)
    if bw <= 0 or bh <= 0 or width <= 0 or height <= 0:
        return []
    sx, sy = width / bw, height / bh
    out = []
    for r in rects:
        left = math.floor((r["x"] - bounds["x"]) * sx) - PAD_PX
        top = math.floor((r["y"] - bounds["y"]) * sy) - PAD_PX
        right = math.ceil((r["x"] + r["w"] - bounds["x"]) * sx) + PAD_PX
        bottom = math.ceil((r["y"] + r["h"] - bounds["y"]) * sy) + PAD_PX
        left, top, right, bottom = max(0, left), max(0, top), min(width, right), min(height, bottom)
        if right > left and bottom > top:
            out.append((left, top, right, bottom))
    return out


def apply(image: Any, rects: list[Rect], bounds: Rect) -> Any:
    """The CGImage with every rect painted black. Unchanged (same object) when no rect falls inside it."""
    import Quartz  # type: ignore

    w, h = int(Quartz.CGImageGetWidth(image)), int(Quartz.CGImageGetHeight(image))
    boxes = pixel_rects(rects or [], bounds, w, h)
    if not boxes:
        return image
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(None, w, h, 8, w * 4, cs, Quartz.kCGImageAlphaPremultipliedLast)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, w, h), image)
    Quartz.CGContextSetRGBFillColor(ctx, 0, 0, 0, 1)
    for left, top, right, bottom in boxes:  # the bitmap's origin is bottom left
        Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(left, h - bottom, right - left, bottom - top))
    return Quartz.CGBitmapContextCreateImage(ctx)


def guard(image: Any, bounds: Rect, pid: int | None = None,
          rects_of: Callable[[int | None], list[Rect] | None] | None = None) -> Any:
    """The image with the app's password fields blacked out; raises Held when they cannot be hidden."""
    rects = (rects_of or secure_rects)(pid)
    if rects is None:
        raise Held()
    return apply(image, rects, bounds)


def _screen_bounds() -> Rect:
    import Quartz  # type: ignore

    b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return {"x": float(b.origin.x), "y": float(b.origin.y), "w": float(b.size.width), "h": float(b.size.height)}


def _encode_jpeg(image: Any, quality: float = 0.85) -> bytes:
    import Quartz  # type: ignore
    from Foundation import NSMutableData  # type: ignore

    data = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
    Quartz.CGImageDestinationAddImage(dest, image, {Quartz.kCGImageDestinationLossyCompressionQuality: quality})
    if not Quartz.CGImageDestinationFinalize(dest):
        raise RuntimeError("JPEG encoding failed")
    return bytes(data)


def mask_jpeg(data: bytes, view: Rect | None = None, pid: int | None = None,
              rects_of: Callable[[int | None], list[Rect] | None] | None = None) -> bytes:
    """JPEG (or PNG) bytes of `view` (screen points; None = the main display) with password fields blacked out,
    as JPEG. The same bytes back when nothing needed hiding. Raises Held when they cannot be hidden."""
    rects = (rects_of or secure_rects)(pid)
    if rects is None:
        raise Held()
    if not data or not rects:
        return data
    from spacedive.see.screen import image_from_bytes

    image = image_from_bytes(data)
    if image is None:
        raise Held("the picture could not be read to hide a password field")
    out = apply(image, rects, view or _screen_bounds())
    return data if out is image else _encode_jpeg(out)


def mask_file(path: Path | str, view: Rect | None = None, pid: int | None = None,
              rects_of: Callable[[int | None], list[Rect] | None] | None = None) -> bool:
    """mask_jpeg on a file, in place. False when there is no file to mask; raises Held when fields cannot be hidden."""
    p = Path(path)
    if not p.exists():
        return False
    data = p.read_bytes()
    out = mask_jpeg(data, view, pid, rects_of)
    if out is not data:
        p.write_bytes(out)
    return True


def wait_unheld(stopped: Callable[[], bool], pid: int | None = None, max_s: float | None = None,
                rects_of: Callable[[int | None], list[Rect] | None] | None = None,
                sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> bool:
    """Wait in HOLD_POLL_S steps until the password fields can be hidden again. True = pictures may go; False =
    still held after `max_s` or stopped by the person."""
    read = rects_of or secure_rects
    end = clock() + (HOLD_MAX_S if max_s is None else max_s)
    while True:
        if read(pid) is not None:
            return True
        if stopped() or clock() >= end:
            return False
        sleep(HOLD_POLL_S)
