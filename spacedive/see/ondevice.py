"""On-device reading of a window capture: Apple Vision text + local geometry. No upload, no model call.

``read(image)`` returns text lines with boxes (``VNRecognizeTextRequest``, accurate level, no language
correction: 60-100 ms for a 1280×800 window on Apple silicon; the fast level was measured at ~12 ms but
missed "whale", garbled "10:00" and merged 2048 tiles, so it is not used).

``elements(...)`` turns that into clickable boxes:

* text      every line of text, with the flat-coloured box around it when there is one (a clip on a
            timeline, a tile, an event, a canvas button) found by growing a same-colour region in numpy;
* cells     a grid inferred from a row of column headers and a column of row labels (calendar week,
            spreadsheet-like canvases): "Thu 17 · 10:00" becomes a box without any text in it.

Boxes are fractions of the image {left, top, right, bottom} (top-left origin).
"""
from __future__ import annotations

import re
import time
from typing import Any

MAX_REGION_FRACTION = 0.25    # a "box around the text" larger than this is the page, not a control
GRID_MIN = 3                  # headers / row labels needed to call it a grid
MAX_CELLS = 96
TIME_LABEL = re.compile(r"^\s*\d{1,2}([:.]\d{2})?\s*([ap]\.?m\.?)?\s*$", re.I)


def read(image: Any, *, level: str = "accurate", languages: list[str] | None = None) -> dict[str, Any]:
    """Text lines of a CGImage: {"texts": [{"text", "confidence", "box"}], "ms"}."""
    import Vision  # type: ignore

    t0 = time.perf_counter()
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, {})
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelFast if level == "fast" else Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    if languages:
        req.setRecognitionLanguages_(languages)
    ok, _err = handler.performRequests_error_([req], None)
    texts = []
    for obs in (req.results() or []) if ok else []:
        cands = obs.topCandidates_(1)
        if not cands:
            continue
        s = str(cands[0].string()).strip()
        if not s:
            continue
        b = obs.boundingBox()   # normalized, bottom-left origin
        box = {"left": float(b.origin.x), "right": float(b.origin.x + b.size.width),
               "top": float(1 - b.origin.y - b.size.height), "bottom": float(1 - b.origin.y)}
        texts.append({"text": s, "confidence": round(float(cands[0].confidence()), 2), "box": _clamp(box)})
    return {"texts": texts, "ms": round((time.perf_counter() - t0) * 1000)}


def _clamp(b: dict[str, float]) -> dict[str, float]:
    return {k: min(1.0, max(0.0, v)) for k, v in b.items()}


def centre(b: dict[str, float]) -> tuple[float, float]:
    return (b["left"] + b["right"]) / 2, (b["top"] + b["bottom"]) / 2


# ------------------------------------------------------------------ flat-colour region around a text


def region_around(px: Any, box: dict[str, float], tol: int = 18, fill: float = 0.85) -> dict[str, float] | None:
    """The same-coloured rectangle that encloses a text box (a clip, tile, chip, button), or None.

    The background colour is the median of a thin ring just outside the text. Edges grow while the
    next column/row is at least `fill` of that colour; the region must be closed on all four sides."""
    import numpy as np

    h, w = px.shape[:2]
    l, r = int(box["left"] * w), int(box["right"] * w)  # noqa: E741
    t, b = int(box["top"] * h), int(box["bottom"] * h)
    if r - l < 2 or b - t < 2:
        return None
    pad = 3
    l0, r0, t0, b0 = max(0, l - pad), min(w - 1, r + pad), max(0, t - pad), min(h - 1, b + pad)
    ring = np.concatenate([px[t0, l0:r0], px[b0, l0:r0], px[t0:b0, l0], px[t0:b0, r0]])
    if len(ring) == 0:
        return None
    bg = np.median(ring, axis=0)
    # Work in a local window: a control is never wider than half the image or taller than a third.
    lw, rw = max(0, l - min(w // 2, 480)), min(w, r + min(w // 2, 480))
    tw, bw = max(0, t - min(h // 3, 140)), min(h, b + min(h // 3, 140))
    lo = np.clip(bg - tol, 0, 255).astype(np.uint8)
    hi = np.clip(bg + tol, 0, 255).astype(np.uint8)

    def same(block: Any) -> Any:
        return ((block >= lo) & (block <= hi)).all(axis=2)

    L, R, T, B = l0 - lw, r0 - lw, t0 - tw, b0 - tw
    for _ in range(2):
        cols = same(px[T + tw:B + tw + 1, lw:rw]).mean(axis=0)
        left = _run(cols, L, -1, fill)
        right = _run(cols, R, 1, fill)
        if left is None or right is None:
            return None
        L, R = left, right
        rows = same(px[tw:bw, L + lw:R + lw + 1]).mean(axis=1)
        top = _run(rows, T, -1, fill)
        bottom = _run(rows, B, 1, fill)
        if top is None or bottom is None:
            return None
        T, B = top, bottom
    out = {"left": (L + lw) / w, "right": (R + lw + 1) / w, "top": (T + tw) / h, "bottom": (B + tw + 1) / h}
    area = (out["right"] - out["left"]) * (out["bottom"] - out["top"])
    if area > MAX_REGION_FRACTION or (R - L) < (r - l) or (B - T) < (b - t):
        return None
    return out


def _run(fracs: Any, start: int, step: int, fill: float, gap: int = 3) -> int | None:
    """Walk from `start` while fracs >= fill; the last index inside. None if the walk hits the window edge.
    Thin interruptions (a playhead, a grid line: up to `gap` px) do not end the box."""
    import numpy as np

    n = len(fracs)
    start = min(max(start, 0), n - 1)
    seq = fracs[start::-1] if step < 0 else fracs[start:]
    bad = seq < fill
    if gap > 0 and len(bad) > gap:
        # an edge is `gap`+1 bad entries in a row; shorter runs are bridged
        win = np.convolve(bad.astype(np.int8), np.ones(gap + 1, dtype=np.int8), mode="valid")
        idx = np.nonzero(win == gap + 1)[0]
        if len(idx) == 0:
            return None
        k = int(idx[0])
    else:
        hits = np.nonzero(bad)[0]
        if len(hits) == 0:
            return None                  # open on this side: not a closed box
        k = int(hits[0])
    if k == 0:
        return start                     # the ring itself is not uniform: keep the text edge
    return start - (k - 1) if step < 0 else start + (k - 1)


# ------------------------------------------------------------------ grids


def _aligned(items: list[dict], axis: str, tol: float) -> list[list[dict]]:
    """Group text items whose centre on `axis` ('y' = same row, 'x' = same column) agrees within tol."""
    key = (lambda it: centre(it["box"])[1]) if axis == "y" else (lambda it: centre(it["box"])[0])
    groups: list[list[dict]] = []
    for it in sorted(items, key=key):
        if groups and abs(key(it) - key(groups[-1][-1])) <= tol:
            groups[-1].append(it)
        else:
            groups.append([it])
    return groups


def _even(values: list[float], slack: float = 0.35) -> bool:
    gaps = [b - a for a, b in zip(values, values[1:])]
    if len(gaps) < 2:
        return False
    mean = sum(gaps) / len(gaps)
    return mean > 0 and all(abs(g - mean) <= slack * mean for g in gaps)


def grid(texts: list[dict]) -> dict[str, Any] | None:
    """Column headers (one row of ≥3 evenly spaced labels) × row labels (one column of ≥3 evenly spaced
    labels left of and below the headers). Returns {"columns": [...], "rows": [...]} with bands, or None."""
    short = [t for t in texts if len(t["text"]) <= 24]
    best_cols = None
    for row in _aligned(short, "y", 0.008):
        if len(row) < GRID_MIN:
            continue
        row = sorted(row, key=lambda it: centre(it["box"])[0])
        xs = [centre(it["box"])[0] for it in row]
        if _even(xs) and (best_cols is None or len(row) > len(best_cols)):
            best_cols = row
    if best_cols is None:
        return None
    head_bottom = max(it["box"]["bottom"] for it in best_cols)
    first_x = min(it["box"]["left"] for it in best_cols)
    best_rows = None
    candidates = [t for t in short if t["box"]["top"] > head_bottom and t["box"]["right"] <= first_x + 0.02]
    for col in _aligned(candidates, "x", 0.012):
        if len(col) < GRID_MIN:
            continue
        col = sorted(col, key=lambda it: centre(it["box"])[1])
        ys = [centre(it["box"])[1] for it in col]
        if _even(ys) and (best_rows is None or len(col) > len(best_rows)):
            best_rows = col
    if best_rows is None:
        return None
    xs = [centre(it["box"])[0] for it in best_cols]
    pitch_x = (xs[-1] - xs[0]) / (len(xs) - 1)
    columns = [{"label": it["text"], "from": x - pitch_x / 2, "to": x + pitch_x / 2} for it, x in zip(best_cols, xs)]
    ys = [centre(it["box"])[1] for it in best_rows]
    pitch_y = (ys[-1] - ys[0]) / (len(ys) - 1)
    # Times label the line where their hour starts (calendar convention); other row labels sit in the middle.
    top_aligned = sum(bool(TIME_LABEL.match(it["text"])) for it in best_rows) >= len(best_rows) / 2
    rows = []
    for it, y in zip(best_rows, ys):
        start = it["box"]["top"] - 0.004 if top_aligned else y - pitch_y / 2
        rows.append({"label": it["text"], "from": start, "to": start + pitch_y})
    return {"columns": columns, "rows": rows}


# ------------------------------------------------------------------ elements


def elements(reading: dict[str, Any], px: Any = None, goal: str = "") -> list[dict[str, Any]]:
    """Clickable boxes from one reading: [{"kind": "text"|"cell", "label", "box", "text_box"?}]."""
    out: list[dict[str, Any]] = []
    texts = reading.get("texts") or []
    for t in texts:
        box = region_around(px, t["box"]) if px is not None and len(t["text"]) <= 30 else None
        out.append({"kind": "text", "label": t["text"], "box": box or t["box"], "text_box": t["box"], "region": box is not None})
    g = grid(texts)
    if g:
        cells = [{"kind": "cell", "label": f"{c['label']} · {r['label']}",
                  "box": _clamp({"left": c["from"], "right": c["to"], "top": r["from"], "bottom": r["to"]})}
                 for r in g["rows"] for c in g["columns"]]
        if len(cells) > MAX_CELLS:
            words = {w.lower() for w in re.findall(r"\w{2,}", goal)}
            def hit(cell: dict) -> bool:
                return any(w in cell["label"].lower() or cell["label"].lower().startswith(w[:3]) for w in words)
            cells = [c for c in cells if hit(c)][:MAX_CELLS]
        out.extend(cells)
    return out
