"""Did the picture change? A click in a canvas app (drawing apps, online documents and sheets, maps, games) often
leaves the Accessibility tree as it was while the window clearly changed. The screen loop asks this before it tells
the model "that click changed nothing".

Only frames already allowed are used: nothing here captures unless Screen Recording is on (screen.capture_allowed,
a read-only check that never prompts). Memory only; no picture is kept or sent anywhere."""
from __future__ import annotations

import os
from typing import Any

GRID = 32                                                      # the window is judged as GRID x GRID tiles
TILE_DELTA = float(os.environ.get("SPACEDIVE_MOVED_DELTA", "12"))   # mean colour change (0-255) that marks a tile
TILE_SHARE = float(os.environ.get("SPACEDIVE_MOVED_SHARE", "0.02"))  # share of tiles that must change


def tiles(frame: Any, n: int = GRID) -> Any:
    """The frame as an n x n x 3 array of tile means (numpy), drawn small first so it stays cheap."""
    import numpy as np

    from spacedive.see import screen as scr

    if "tiles" in frame.cache:
        return frame.cache["tiles"]
    w, h = frame.size
    scale = min(1.0, (n * 4) / max(1, w), (n * 4) / max(1, h))
    raw, pw, ph = scr.rgba(frame.image, scale)
    px = np.frombuffer(raw, dtype=np.uint8).reshape(ph, pw, 4)[:, :, :3].astype(np.float32)
    out = tile_means(px, n)
    frame.cache["tiles"] = out
    return out


def tile_means(px: Any, n: int = GRID) -> Any:
    """Mean colour per tile of an (h, w, 3) array; edges that do not divide evenly join the last tile."""
    import numpy as np

    h, w = px.shape[:2]
    ys = np.linspace(0, h, n + 1).astype(int)
    xs = np.linspace(0, w, n + 1).astype(int)
    out = np.zeros((n, n, 3), dtype=np.float32)
    for i in range(n):
        for j in range(n):
            cell = px[ys[i]:max(ys[i + 1], ys[i] + 1), xs[j]:max(xs[j + 1], xs[j] + 1)]
            out[i, j] = cell.reshape(-1, 3).mean(axis=0) if cell.size else 0.0
    return out


def differ(a: Any, b: Any, delta: float = TILE_DELTA, share: float = TILE_SHARE) -> bool:
    """True when more than `share` of the tiles moved by more than `delta` (mean over the colour channels)."""
    import numpy as np

    if a is None or b is None or a.shape != b.shape:
        return False
    moved = np.abs(a - b).mean(axis=2) > delta
    return float(moved.mean()) > share


def held() -> Any:
    """The frame the screen cache holds right now (the one the last decision looked at), without capturing."""
    from spacedive.see import screen as scr

    lock = getattr(scr.CACHE, "_lock", None)
    if lock is None:
        return getattr(scr.CACHE, "_frame", None)
    with lock:
        return getattr(scr.CACHE, "_frame", None)


def after(before: Any) -> bool:
    """Capture the same app's window again (only with Screen Recording already on) and say whether it changed.
    False whenever it cannot tell: no frame before, no permission, a different window, any capture error."""
    from spacedive.see import screen as scr

    if before is None or not getattr(before, "pid", 0) or not scr.capture_allowed():
        return False
    try:
        now = scr.CACHE.get(before.pid, wait_s=0.0)
        if now is None or now is before or getattr(now, "window_id", 0) != getattr(before, "window_id", 0):
            return False
        return differ(tiles(before), tiles(now))
    except Exception:  # noqa: BLE001  (a failed look only means: the Accessibility check decides alone)
        return False
