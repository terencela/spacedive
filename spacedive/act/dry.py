"""Dry run for the desktop loop: the real screen is read and the step is planned, nothing is posted.

``DryDesktop`` wraps a Desktop. Reading (observe, view, screenshot, fresh …) passes through; every input
(act, drag, click_at) is recorded in ``planned`` and the buddy pointer is shown at the target instead. The
Agent stops after the first planned step (the screen cannot change, so a second step would be a guess) and
reports status "dry_run" with what it would have done.
"""
from __future__ import annotations

from typing import Any


def _centre(rect: dict[str, float] | None) -> tuple[float, float] | None:
    if not rect:
        return None
    try:
        return float(rect["x"]) + float(rect["w"]) / 2, float(rect["y"]) + float(rect["h"]) / 2
    except (KeyError, TypeError, ValueError):
        return None


def show(label: str, at: tuple[float, float] | None) -> None:
    """The buddy flies to `at` with `label` (or just shows the caption). Never posts input."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if not b.available:
            return
        if at is not None:
            b.point(at[0], at[1], label=label[:60])
        else:
            b.caption(label[:80])
    except Exception:  # noqa: BLE001  (showing is best effort; the plan is printed either way)
        pass


class DryDesktop:
    dry = True

    def __init__(self, desktop: Any, *, show_fn=show) -> None:
        self._desktop = desktop
        self._show = show_fn
        self.planned: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:  # observe, view, screenshot, fresh, close …: read-only, passed through
        return getattr(self._desktop, name)

    def _plan(self, kind: str, label: str, at: tuple[float, float] | None, text: str | None = None,
              shown: bool = False) -> dict[str, Any]:
        step = {"kind": kind, "label": label, "at": at, "text": text}
        self.planned.append(step)
        words = describe(step)
        print(f"  ◌ [dry] {words}" + (f" at ({at[0]:.0f}, {at[1]:.0f})" if at else ""), flush=True)
        if not shown:
            self._show(words, at)
        return {"executed": None, "dry": True}

    def act(self, action: dict[str, Any], page: dict[str, Any], text: str | None = None, force: bool = False) -> dict[str, Any]:
        kind = str(action.get("kind"))
        # The Agent already flew the buddy to clicks and fields (fly_before_act); other steps get shown here.
        return self._plan(kind, str(action.get("label") or ""), _centre(action.get("rect")), text, shown=kind in FLOWN)

    def drag(self, action: dict[str, Any], page: dict[str, Any], sink: Any = None) -> dict[str, Any]:
        return self._plan("drag", str(action.get("label") or ""), _centre(action.get("rect")), shown=True)

    def click_at(self, x: float, y: float, page: dict[str, Any], count: int = 1) -> dict[str, Any]:
        return self._plan("double_click" if count == 2 else "click", "the point I found", (float(x), float(y)), shown=True)


FLOWN = frozenset({"click", "fill", "double_click", "right_click"})


_VERBS = {"click": "click", "double_click": "double-click", "right_click": "right-click", "fill": "type into",
          "key": "press", "scroll": "scroll", "open_app": "open", "menu": "choose", "drag": "drag", "wait": "wait"}


def describe(step: dict[str, Any]) -> str:
    verb = _VERBS.get(step["kind"], step["kind"])
    if step["kind"] == "fill" and step.get("text"):
        return f"would type “{step['text']}” into {step['label']}"
    return f"would {verb} {step['label']}".rstrip()


def summary(planned: list[dict[str, Any]]) -> str:
    if not planned:
        return "Dry run: nothing to do on this screen."
    return "Dry run: I " + "; then ".join(describe(s) for s in planned) + ". Nothing was clicked."
