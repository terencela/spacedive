"""Build the live-mode test fixtures (no screen, no speakers):
- tests/fixtures/live/calendar.jpg: a Calendar-style week view, "Crit" on Tuesday 15 Dec 14:00-15:00.
- tests/fixtures/live/crit.wav: "Can you move the crit to tomorrow?" rendered by `say -o` (never played), 16 kHz mono.

Run: uv run python scripts/make_live_fixtures.py
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "live"
W, H = 1280, 800
LEFT, TOP, HOUR_H = 70, 120, 64
DAYS = ["Mon 14", "Tue 15", "Wed 16", "Thu 17", "Fri 18"]
FIRST_HOUR = 9


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for p in ("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc", "/Library/Fonts/Arial.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def calendar() -> dict:
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    col_w = (W - LEFT) / len(DAYS)
    d.rectangle([0, 0, W, 50], fill="#ececec")
    d.text((20, 14), "Calendar", font=font(20), fill="#333")
    d.text((LEFT, 62), "December 2026", font=font(28), fill="#111")
    for i, day in enumerate(DAYS):
        x = LEFT + i * col_w
        d.line([x, TOP - 20, x, H], fill="#ddd")
        today = i == 1
        d.text((x + 10, TOP - 18), day + ("  today" if today else ""), font=font(16), fill="#d33" if today else "#444")
    for h in range(FIRST_HOUR, 19):
        y = TOP + (h - FIRST_HOUR) * HOUR_H
        d.line([LEFT, y, W, y], fill="#eee")
        d.text((14, y - 8), f"{h}:00", font=font(14), fill="#888")
    # The crit: Tuesday 14:00-15:00
    x0 = LEFT + 1 * col_w + 4
    y0 = TOP + (14 - FIRST_HOUR) * HOUR_H + 2
    box = [x0, y0, x0 + col_w - 8, y0 + HOUR_H - 4]
    d.rounded_rectangle(box, radius=6, fill="#cfe3ff", outline="#3b82f6")
    d.text((x0 + 8, y0 + 6), "Crit", font=font(17), fill="#1e3a8a")
    d.text((x0 + 8, y0 + 30), "Reviewing the latest designs with Alex", font=font(11), fill="#1e3a8a")
    # Another event so the model has to pick the right one
    x1 = LEFT + 3 * col_w + 4
    y1 = TOP + (10 - FIRST_HOUR) * HOUR_H + 2
    d.rounded_rectangle([x1, y1, x1 + col_w - 8, y1 + HOUR_H - 4], radius=6, fill="#dcfce7", outline="#16a34a")
    d.text((x1 + 8, y1 + 6), "Standup", font=font(17), fill="#14532d")
    OUT.mkdir(parents=True, exist_ok=True)
    img.save(OUT / "calendar.jpg", quality=88)
    crit = {"x": (box[0] + box[2]) / 2, "y": (box[1] + box[3]) / 2}
    wed = {"x": crit["x"] + col_w, "y": crit["y"]}
    meta = {"size": [W, H], "crit_center": crit, "wednesday_same_time": wed, "column_width": col_w,
            "hour_height": HOUR_H}
    (OUT / "calendar.json").write_text(json.dumps(meta, indent=1))
    return meta


def speech() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        aiff = Path(tmp) / "crit.aiff"
        subprocess.run(["say", "-o", str(aiff), "Can you move the crit to tomorrow?"], check=True)  # file only
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(OUT / "crit.wav")],
                       check=True)


if __name__ == "__main__":
    print(calendar())
    speech()
    print("wrote", OUT)
