"""`spacedive live` — talk to the Mac while it watches the front window and acts.

  spacedive live                      mic + front window + speaker (Ctrl-C stops)
  spacedive live --provider openai    OpenAI Realtime instead of Gemini Live
  spacedive live --text "…"           type the request instead of speaking (still sees and acts)
  spacedive live --mute               no spoken replies (transcripts only)
  SPACEDIVE_MODE=live spacedive       same as `spacedive live`

Env: SPACEDIVE_LIVE_MODEL (gemini-4-live), SPACEDIVE_LIVE_OPENAI_MODEL (gpt-realtime-2.1), SPACEDIVE_LIVE_FPS (1),
SPACEDIVE_LIVE_MAX_SIDE (1024), SPACEDIVE_LIVE_ECHO (gate|off), SPACEDIVE_LIVE_VOICE, SPACEDIVE_LIVE_BLOCKING=1.
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, timedelta
from pathlib import Path

import argparse
import asyncio
import sys
from typing import Any


def session_cap() -> float:
    """Minutes one Live session may run (SPACEDIVE_LIVE_MAX_MIN, default 15)."""
    return float(os.environ.get("SPACEDIVE_LIVE_MAX_MIN") or 15)


def daily_cap() -> float:
    """Live minutes per day (SPACEDIVE_LIVE_DAILY_MIN, default 60). About $0.03 per minute on Gemini 4 Live."""
    return float(os.environ.get("SPACEDIVE_LIVE_DAILY_MIN") or 60)


def _usage_file() -> Path:
    return Path(os.environ.get("SPACEDIVE_LOG_DIR") or Path.home() / "Library/Application Support/Spacedive") / "live-usage.json"


def _usage() -> dict:
    try:
        return json.loads(_usage_file().read_text())
    except Exception:
        return {}


def minutes_left() -> float:
    return daily_cap() - float(_usage().get(date.today().isoformat(), 0))


def add_minutes(n: float) -> None:
    u = {k: v for k, v in _usage().items() if k >= (date.today() - timedelta(days=30)).isoformat()}
    u[date.today().isoformat()] = round(float(u.get(date.today().isoformat(), 0)) + n, 2)
    f = _usage_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(u))


def _printer(ev: dict[str, Any]) -> None:
    k = ev["type"]
    if k == "heard":
        print(f"  you: {ev['text']}", flush=True)
    elif k == "said":
        print(f"  spacedive: {ev['text']}", flush=True)
    elif k == "tool_calls":
        for c in ev["calls"]:
            print(f"  → {c['name']} {c['args']}", flush=True)
    elif k == "tool_result":
        print(f"    {ev['result']}", flush=True)
    elif k == "barge_in":
        print("  ✋ barge-in", flush=True)
    elif k in ("error", "frame_error"):
        print(f"  ! {ev['message']}", flush=True)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="spacedive live", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--provider", choices=["gemini", "openai"])
    p.add_argument("--text", help="send this request as text instead of using the microphone")
    p.add_argument("--mute", action="store_true", help="do not play spoken replies")
    p.add_argument("--fps", type=float, help="frames per second (max 1 for Gemini, 0.5 for OpenAI)")
    p.add_argument("--device", help="input device index or name")
    args = p.parse_args(argv)

    from spacedive import local

    if local.enabled():
        print("Live mode streams your voice and the front window to a cloud model, so it is off in local-only mode.",
              file=sys.stderr)
        return 2
    from spacedive.live import keys, protocol

    try:
        provider, key = keys.pick(args.provider)
    except keys.MissingKey as e:
        print(str(e), file=sys.stderr)
        return 2
    from spacedive.live.hands import MacHands
    from spacedive.live.media import MicSource, NullPlayer, SpeakerPlayer, WindowFrames
    from spacedive.live.session import LiveSession
    from spacedive.live.tools import ToolBox
    from spacedive.see import watch

    adapter = protocol.adapter(provider)
    try:
        hands = MacHands()
    except SystemExit as e:
        print(str(e), file=sys.stderr)
        return 2
    device = int(args.device) if args.device and args.device.isdigit() else args.device
    player = NullPlayer() if args.mute else SpeakerPlayer(adapter.out_rate)
    session = LiveSession(adapter, key, ToolBox(hands), audio=None if args.text else MicSource(device=device),
                          frames=WindowFrames(), player=player, fps=args.fps, text=args.text, on_event=_printer,
                          watcher=watch.get())
    model = getattr(adapter, "model", provider)
    print(f"Spacedive live · {provider} {model} · {session.fps:g} fps · Ctrl-C stops", flush=True)
    left = minutes_left()
    if left <= 0:
        print(f"Live limit reached for today ({daily_cap():g} min). Set SPACEDIVE_LIVE_DAILY_MIN to change it.", file=sys.stderr)
        return 1
    cap = min(session_cap(), left)
    started = time.monotonic()
    try:
        m = asyncio.run(asyncio.wait_for(session.run(), timeout=cap * 60))
    except asyncio.TimeoutError:
        print(f"\nstopped: {cap:g} min limit")
        m = {"errors": []}
    except KeyboardInterrupt:
        print("\nstopped")
        m = {"errors": []}
    finally:
        add_minutes((time.monotonic() - started) / 60)
    if m["errors"]:
        print("  ! " + "; ".join(m["errors"]), file=sys.stderr)
        return 1
    return 0
