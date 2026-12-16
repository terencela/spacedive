"""Live smoke test against the real realtime API, with fixtures only: no screen, mic, speakers or input events.

Sends tests/fixtures/live/calendar.jpg as the "front window" and crit.wav ("Can you move the crit to tomorrow?",
rendered by `say -o`, never played). The hands only record. Passes when the model drags (or clicks) from the Crit
event on Tuesday to Wednesday. Prints time from end of speech to first tool call and to first audio byte.

  uv run python scripts/live_smoke.py [--provider gemini|openai] [--runs 1]

Needs GEMINI_API_KEY or OPENAI_API_KEY (env, ~/Documents/Spacedive/.env, or Keychain). Without one it exits 0 with SKIP.
Cost per run: about 3 s of audio in, 1-3 frames, a few seconds of audio out (Gemini free tier: $0; paid: < $0.01).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "live"
sys.path.insert(0, str(ROOT))


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            if k.strip() in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY") and v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class RecordingHands:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def front_app(self) -> str:
        return "Calendar"

    def elements(self) -> list[dict[str, Any]]:
        return []  # a canvas-like calendar: nothing in the AX tree, the model must use the picture

    def element_center(self, eid: str) -> tuple[float, float]:
        raise ValueError("no elements here; use x, y from the frame")

    def click_element(self, eid: str) -> None:
        raise ValueError("no elements here")

    fill_element = click_element

    def describe_at(self, x: float, y: float) -> str:
        return ""

    def click(self, x, y, button="left", count=1) -> None:  # noqa: ANN001
        self.calls.append(("click", round(x), round(y), button, count))

    def type_text(self, text: str) -> None:
        self.calls.append(("type", text))

    def key(self, combo: str) -> None:
        self.calls.append(("key", combo))

    def drag(self, x1, y1, x2, y2) -> None:  # noqa: ANN001
        self.calls.append(("drag", round(x1), round(y1), round(x2), round(y2)))

    def scroll(self, direction, amount, x, y) -> None:  # noqa: ANN001
        self.calls.append(("scroll", direction, amount))

    def open_app(self, name: str) -> None:
        self.calls.append(("open_app", name))

    def run_script(self, script: str) -> str:
        self.calls.append(("script", script))
        return "Done (recorded, not run)"


def judge(calls: list[tuple], meta: dict[str, Any]) -> tuple[bool, str]:
    cx, cy = meta["crit_center"]["x"], meta["crit_center"]["y"]
    col = meta["column_width"]
    for c in calls:
        if c[0] == "drag":
            _, x1, y1, x2, y2 = c
            from_ok = abs(x1 - cx) < col / 2 and abs(y1 - cy) < meta["hour_height"]
            to_ok = abs(x2 - (cx + col)) < col / 2 and abs(y2 - cy) < meta["hour_height"] * 1.5
            return from_ok and to_ok, f"drag {c[1:]} (crit {cx:.0f},{cy:.0f} → wed {cx + col:.0f},{cy:.0f})"
        if c[0] == "script" and "crit" in c[1].lower():
            return True, "run_script on Calendar mentioning the crit"
    return False, f"no drag; calls: {calls}"


async def one(provider: str, key: str) -> dict[str, Any]:
    from spacedive import broker
    from spacedive.live import protocol
    from spacedive.live.media import FileAudio, FileFrames, NullPlayer
    from spacedive.live.session import LiveSession
    from spacedive.live.tools import ToolBox

    broker.use(broker.Broker(broker.AutoApprover(True), None, policy="risky"))
    meta = json.loads((FIX / "calendar.json").read_text())
    hands = RecordingHands()
    player = NullPlayer()
    audio = FileAudio(FIX / "crit.wav", speed=1.0)

    def stop(s: LiveSession) -> bool:
        acted = any(r["call"]["name"] in ("drag", "run_script") for r in s.results)
        return acted and s.turns >= 1

    s = LiveSession(protocol.adapter(provider), key, ToolBox(hands), audio=audio,
                    frames=FileFrames(FIX / "calendar.jpg", points=tuple(meta["size"])), player=player,
                    timeout=45, stop_when=stop,
                    on_event=lambda ev: print(f"   {ev['type']}: {ev.get('text') or ev.get('calls') or ev.get('result') or ''}")
                    if ev["type"] in ("heard", "said", "tool_calls", "tool_result", "error") else None)
    m = await s.run()
    ok, why = judge(hands.calls, meta)
    m.update({"pass": ok, "why": why, "audio_out_s": round(len(player.received) / 2 / 24000, 2)})
    return m


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", choices=["gemini", "openai"])
    p.add_argument("--runs", type=int, default=1)
    args = p.parse_args()
    _load_env(Path.home() / "Documents" / "Spacedive" / ".env")
    from spacedive.live import keys

    try:
        provider, key = keys.pick(args.provider)
    except keys.MissingKey:
        print("SKIP: no GEMINI_API_KEY / OPENAI_API_KEY (env, ~/Documents/Spacedive/.env, Keychain spacedive/gemini|openai)")
        return 0
    results = []
    for i in range(args.runs):
        print(f"run {i + 1} · {provider}")
        m = asyncio.run(one(provider, key))
        print(json.dumps(m, indent=1))
        results.append(m)
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
