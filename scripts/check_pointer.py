"""Check pointing, marks and Guide mode on the real screen. Draws only: it never clicks, types or uses the mic.

    uv run python scripts/check_pointer.py                       # buddy + marks on the app in front
    uv run python scripts/check_pointer.py --guide "how do I add a page number?"   # the real Guide walk

1. Rebuilds bin/spacedive-buddy when its Swift sources are newer (an old build has no landing ack, no ring labels).
2. Reads the front window through Accessibility and, for up to three of its controls: the buddy flies there and
   lands, a ring with a label, an arrow and a caption appear. Each line prints the control, its top-left point
   coordinates and the landing status (landed = the buddy acknowledged; legacy/timeout = old or stuck buddy).
3. With --guide: runs Guide mode with the screen watcher; click the marked controls yourself, it follows.
Stop any time with Ctrl-C (the marks go with the buddy).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def ensure_buddy() -> Path:
    from spacedive.pointer.buddy import stale_sources

    exe = ROOT / "bin" / "spacedive-buddy"
    newer = stale_sources(exe, ROOT / "apps/mac/buddy") if exe.exists() else ["(missing)"]
    if newer:
        print(f"building the buddy ({', '.join(newer[:3])} changed)…", flush=True)
        subprocess.run([str(ROOT / "apps/mac/scripts/build-buddy.sh")], check=True)
    return exe


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--guide", help="run Guide mode for this question (you click, it shows the next step)")
    p.add_argument("--steps", type=int, default=3, help="controls to mark in the plain check")
    args = p.parse_args()
    os.environ.pop("SPACEDIVE_BUDDY_OFF", None)
    exe = ensure_buddy()
    os.environ["SPACEDIVE_BUDDY"] = str(exe)
    from spacedive.pointer import buddy
    from spacedive.see.desktop import Desktop

    b = buddy.get()
    b.send(cmd="state", state="idle")
    print("buddy:", exe, "| says hello:", b._hello.wait(1.0), "| knows:", sorted(b.caps) or "nothing (old build)")
    try:
        if args.guide:
            from spacedive.modes import guide

            os.environ.setdefault("SPACEDIVE_GUIDE", "ask")
            print("guide:", guide.handle(args.guide))
            return 0
        desk = Desktop(apps=[])
        screen = desk.observe(screenshot=False)
        controls = [a for a in screen.get("actions") or [] if a.get("rect") and a.get("kind") == "click"][: args.steps]
        print(f"front: {screen.get('app')} · {screen.get('title')!r} · {len(controls)} controls to mark")
        from spacedive.modes.guide import arrow_for

        for a in controls:
            r = a["rect"]
            words = f"This is {a.get('label') or 'a control'}"[:40]
            landed = b.fly_and_wait(r["x"] + r["w"] / 2, r["y"] + r["h"] / 2, words)
            b.ring(r, secs=4, label=words)
            b.arrow(*arrow_for(r, screen.get("view")), secs=4)
            b.caption(words, secs=4)
            print(f"  {a.get('label')!r:32} at x={r['x']:.0f} y={r['y']:.0f} w={r['w']:.0f} h={r['h']:.0f} → {landed['status']} "
                  f"in {landed['seconds']}s", flush=True)
            time.sleep(2.5)
        return 0
    except KeyboardInterrupt:
        return 130
    finally:
        b.clear_marks()
        b.state("idle")
        time.sleep(0.5)
        b.close()


if __name__ == "__main__":
    raise SystemExit(main())
