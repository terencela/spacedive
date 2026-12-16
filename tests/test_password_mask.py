"""Password fields are blacked out before a picture is encoded (spacedive/see/mask.py); while one cannot be hidden no
picture leaves: capture and the live stream give no frame, the desktop agent waits and then stops with a reason.
Also: the front window skips fully transparent windows (spacedive/see/screen.py)."""
from __future__ import annotations

import threading

import numpy as np
import pytest
import Quartz  # type: ignore

from spacedive.see import mask, screen


def _image(w: int = 100, h: int = 60, rgb=(200, 120, 40)):
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(None, w, h, 8, w * 4, cs, Quartz.kCGImageAlphaPremultipliedLast)
    Quartz.CGContextSetRGBFillColor(ctx, rgb[0] / 255, rgb[1] / 255, rgb[2] / 255, 1)
    Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, w, h))
    return Quartz.CGBitmapContextCreateImage(ctx)


def _array(img):
    raw, w, h = screen.rgba(img)
    return np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 4)[:, :, :3]


def test_rect_is_black_and_the_rest_unchanged():
    img = _image()
    bounds = {"x": 500.0, "y": 300.0, "w": 100.0, "h": 60.0}  # 1 px = 1 point, window at (500, 300)
    out = _array(mask.apply(img, [{"x": 510.0, "y": 310.0, "w": 50.0, "h": 20.0}], bounds))
    p = mask.PAD_PX
    assert (out[10 - p:30 + p, 10 - p:60 + p] == 0).all()  # top-left origin: rows 10..30, columns 10..60
    before = _array(img)
    keep = np.ones(out.shape[:2], bool)
    keep[10 - p:30 + p, 10 - p:60 + p] = False
    assert (out[keep] == before[keep]).all()


def test_scaled_image_maps_points_to_pixels():
    boxes = mask.pixel_rects([{"x": 10, "y": 10, "w": 50, "h": 20}], {"x": 0, "y": 0, "w": 100, "h": 60}, 200, 120)
    assert boxes == [(20 - mask.PAD_PX, 20 - mask.PAD_PX, 120 + mask.PAD_PX, 60 + mask.PAD_PX)]


def test_rects_outside_and_bad_frames_are_ignored():
    assert mask.pixel_rects([{"x": 900, "y": 900, "w": 5, "h": 5}], {"x": 0, "y": 0, "w": 100, "h": 60}, 100, 60) == []
    img = _image()
    assert mask.apply(img, [], {"x": 0, "y": 0, "w": 100, "h": 60}) is img
    assert mask.rect_of((1.0, 2.0), (float("nan"), 3.0)) is None
    assert mask.rect_of((1.0, 2.0), (0.0, 3.0)) is None
    assert mask.rect_of(None, (3.0, 3.0)) is None


def test_held_when_fields_cannot_be_hidden():
    img = _image()
    with pytest.raises(mask.Held):
        mask.guard(img, {"x": 0, "y": 0, "w": 100, "h": 60}, 1, rects_of=lambda pid: None)
    with pytest.raises(mask.Held):
        mask.mask_jpeg(b"\xff\xd8", {"x": 0, "y": 0, "w": 1, "h": 1}, 1, rects_of=lambda pid: None)
    assert mask.guard(img, {"x": 0, "y": 0, "w": 100, "h": 60}, 1, rects_of=lambda pid: []) is img


def test_secure_rects_none_without_accessibility_or_frame(monkeypatch):
    monkeypatch.setattr(mask, "_trusted", lambda: False)
    assert mask.secure_rects(123) is None
    monkeypatch.setattr(mask, "_trusted", lambda: True)
    monkeypatch.setattr(mask, "_focused", lambda pid: (True, None))
    monkeypatch.setattr(mask, "_scanned", lambda pid: [])
    assert mask.secure_rects(123) is None
    r = {"x": 1.0, "y": 2.0, "w": 30.0, "h": 10.0}
    monkeypatch.setattr(mask, "_focused", lambda pid: (True, r))
    assert mask.secure_rects(123) == [r]
    monkeypatch.setattr(mask, "_focused", lambda pid: (False, None))
    assert mask.secure_rects(123) == []


def test_mask_file_blacks_out_in_place(tmp_path):
    from spacedive.see.desktop import Desktop  # noqa: F401  (import check only; no screen)

    raw = mask._encode_jpeg(_image(), 0.95)
    path = tmp_path / "shot.jpg"
    path.write_bytes(raw)
    view = {"x": 0.0, "y": 0.0, "w": 100.0, "h": 60.0}
    assert mask.mask_file(path, view, rects_of=lambda pid: [{"x": 20, "y": 20, "w": 40, "h": 20}]) is True
    out = _array(screen.image_from_bytes(path.read_bytes()))
    assert out[25:35, 25:55].max() < 30  # black (JPEG noise allowed)
    assert out[2:8, 2:8].mean() > 60
    assert mask.mask_file(tmp_path / "missing.jpg", view, rects_of=lambda pid: []) is False


def test_wait_unheld_polls_until_free_and_gives_up():
    answers = iter([None, None, None, []])
    sleeps: list[float] = []
    assert mask.wait_unheld(lambda: False, rects_of=lambda pid: next(answers), sleep=sleeps.append) is True
    assert len(sleeps) == 3
    t = [0.0]

    def tick(s: float) -> None:
        t[0] += s

    assert mask.wait_unheld(lambda: False, rects_of=lambda pid: None, sleep=tick, clock=lambda: t[0]) is False
    assert t[0] >= mask.HOLD_MAX_S
    assert mask.wait_unheld(lambda: True, rects_of=lambda pid: None, sleep=tick) is False


def test_agent_hold_stops_with_reason(monkeypatch):
    from spacedive.act import agent as agent_mod

    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a.cancel = threading.Event()
    a.state = {"status": "ready"}
    a.desktop = object()
    calls = iter([None, None, None, []])
    a.mask_rects = lambda pid: next(calls)
    monkeypatch.setattr(mask, "HOLD_POLL_S", 0.0)
    a._hold_pictures()  # proceeds after three polls
    a.mask_rects = lambda pid: None
    monkeypatch.setattr(mask, "HOLD_MAX_S", 0.05)
    with pytest.raises(agent_mod.TaskStopped, match="password field"):
        a._hold_pictures()
    assert a.state["status"] == "blocked"


def test_live_frames_held(monkeypatch):
    from spacedive.live import media

    monkeypatch.setattr(media, "front_window", lambda: ([7], 42, {"X": 0, "Y": 0, "Width": 100, "Height": 60}, "App"))
    monkeypatch.setattr("spacedive.see.screen.capture_allowed", lambda: True)
    monkeypatch.setattr(Quartz, "CGWindowListCreateImage", lambda *a: _image())
    monkeypatch.setattr(mask, "secure_rects", lambda pid=None: None)
    frames = media.WindowFrames()
    assert frames.grab() is None and frames.held is True
    monkeypatch.setattr(mask, "secure_rects", lambda pid=None: [])
    assert frames.grab() is not None and frames.held is False


def test_front_window_skips_invisible_windows(monkeypatch):
    rows = [
        {"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowAlpha": 0.0, "kCGWindowNumber": 1,
         "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 800, "Height": 600}},
        {"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowAlpha": 1.0, "kCGWindowNumber": 2,
         "kCGWindowOwnerName": "Notes", "kCGWindowBounds": {"X": 10, "Y": 20, "Width": 700, "Height": 500}},
    ]
    monkeypatch.setattr(Quartz, "CGWindowListCopyWindowInfo", lambda *a: rows)
    assert screen.front_window(9)["window_id"] == 2
