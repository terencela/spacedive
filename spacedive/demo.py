"""`spacedive demo ["goal"]`: try Spacedive with no key and no network. Everything is a dry run.

1. A few instant commands (scroll, next tab, type) are planned and shown at your pointer; nothing is posted.
2. A scripted model reads the app in front through Accessibility (read only) and picks the control whose name
   best matches the goal ("click Downloads", default: the first button it sees). The buddy points at it.

Nothing is clicked, typed or sent anywhere. With a key, `spacedive --dry-run "…"` does the same with the real model.
"""
from __future__ import annotations

import re
import sys
from typing import Any, Callable

STEPS = ("scroll down a little", "next tab", 'type "hello from Spacedive"')
_STOP = {"click", "the", "a", "an", "on", "press", "open", "tap", "button", "klick", "klicke", "auf", "den", "die", "das",
         "der", "please", "bitte"}
_CLICKABLE = ("click", "open_app", "menu", "fill", "key")


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"\w+", (s or "").lower()) if w not in _STOP}


def pick(goal: str, actions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The scripted model: most goal words in the label wins; ties go to the earlier (higher on screen) control.
    No goal words, or no match: the first clickable control with a place on screen."""
    usable = [a for a in actions if a.get("kind") in _CLICKABLE and a.get("rect") and a.get("label")]
    if not usable:
        return None
    want = _words(goal)
    if want:
        best = max(usable, key=lambda a: (len(want & _words(str(a["label"]))), -usable.index(a)))
        if want & _words(str(best["label"])):
            return best
    return next((a for a in usable if a.get("kind") == "click"), usable[0])


def _observe() -> dict[str, Any]:
    from spacedive.see.desktop import Desktop

    d = Desktop()
    try:
        return d.observe(screenshot=False)
    finally:
        try:
            d.close()
        except Exception:  # noqa: BLE001
            pass


def run(goal: str = "", *, observe: Callable[[], dict[str, Any]] | None = None, out=print,
        show: Callable[[str, tuple[float, float] | None], None] | None = None, commands: Any = None) -> int:
    from spacedive.act import dry, run_mode
    from spacedive.fast import instant

    show = show or dry.show
    runner = commands or instant.Runner(show=show)
    out("Spacedive demo: a dry run with a scripted model. No key, no network, nothing is clicked.\n")
    with run_mode.forced("dry_run"):
        for said in STEPS:
            out(f"  you say: {said}")
            out(f"  {runner.handle(said, dry=True) or '(not an instant command)'}")
        out("")
        try:
            screen = (observe or _observe)()
        except Exception as e:  # noqa: BLE001  (no Accessibility for this terminal, no display)
            out(f"  Could not read the app in front ({e.__class__.__name__}). Run: spacedive doctor")
            return 1
        app = screen.get("app") or "the app in front"
        target = pick(goal, screen.get("actions") or [])
        out(f"  you say: {goal or 'click the first button'}")
        if target is None:
            out(f"  {app} shows nothing to click.")
            return 0
        step = {"kind": "click" if target.get("kind") != "fill" else "fill", "label": target["label"], "text": None}
        words = dry.describe(step) + f" in {app}"
        out(f"  [dry] {words}")
        r = target["rect"]
        show(words, (r["x"] + r["w"] / 2, r["y"] + r["h"] / 2))
    out("\nThat was the demo. Add a key (spacedive key set), then try: spacedive --dry-run \"your command\"")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[2:] if argv is None else argv)
    if args[:1] in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    return run(" ".join(args))
