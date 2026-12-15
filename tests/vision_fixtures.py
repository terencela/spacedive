"""Fixture screens for vision tests and scripts/bench_vision.py: a stand-in AX snapshot + a fixture window image.

The AX part is what those apps typically expose around a canvas: a few toolbar buttons, nothing inside it.
No real screen is ever captured.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DIR = Path(__file__).resolve().parent / "fixtures" / "vision"
ORIGIN = (100.0, 60.0)   # where the fixture window "sits" on the screen, in points
TRUTH = json.loads((DIR / "truth.json").read_text())

AX = {
    "calendar": ("Calendar", "Calendar", ["Today", "Day", "Week", "Month", "Year", "Add event"], ["Search"]),
    "timeline": ("Final Cut Pro", "Ocean film", ["Play", "Blade", "Select", "Zoom in", "Zoom out"], []),
}
GOALS = {
    "calendar": "click the Thursday 10:00 slot in my calendar",
    "timeline": "select the whale clip in the timeline",
}


def ax_screen(name: str, pid: int = 4242) -> dict[str, Any]:
    from spacedive.see.desktop import KEYS, fingerprint

    app, title, buttons, fields = AX[name]
    acts: list[dict[str, Any]] = []
    for i, label in enumerate(buttons):
        acts.append({"kind": "click", "label": label, "role": "AXButton", "node": 100 + i,
                     "rect": {"x": ORIGIN[0] + 80 + 60 * i, "y": ORIGIN[1] + 2, "w": 50, "h": 22}})
    for i, label in enumerate(fields):
        acts.append({"kind": "fill", "label": label, "role": "AXTextField", "value": "", "node": 200 + i,
                     "rect": {"x": ORIGIN[0] + 600, "y": ORIGIN[1] + 2, "w": 200, "h": 22}})
    for i, a in enumerate(acts):
        a["id"] = f"e{i + 1}"
    acts.append({"id": "wait", "kind": "wait", "label": "Wait for the screen to update"})
    for key, desc in KEYS.items():
        acts.append({"id": f"key:{key}", "kind": "key", "label": desc, "key": key})
    st = {"app": app, "pid": pid, "title": title, "text": title, "actions": acts, "marker": [pid, title, []],
          "page_key": [pid, title, []], "guards": {}, "view": {"x": 0, "y": 0, "w": 1728, "h": 1117}}
    st["fingerprint"] = fingerprint(st)
    return st


def frame(name: str, pid: int = 4242):
    from spacedive.see import screen

    return screen.frame_from_file(str(DIR / f"{name}.png"), origin=ORIGIN, pid=pid, app=AX[name][0], title=AX[name][1])


def truth_rect(name: str, key: str) -> list[float]:
    """Truth box in screen points [x0, y0, x1, y1]."""
    t = TRUTH[name]
    box = t["slot_thursday_10"] if key == "slot" else t["clips"][key]
    return [box[0] + ORIGIN[0], box[1] + ORIGIN[1], box[2] + ORIGIN[0], box[3] + ORIGIN[1]]


def inside(x: float, y: float, rect: list[float]) -> bool:
    return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]
