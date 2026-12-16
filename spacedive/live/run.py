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


class Transcript:
    """Joins transcript pieces into one line per speaker turn. Gemini sends a few words at a time; a line is printed
    when the turn ends, the other side starts, a tool is called or the reply is cut off."""

    def __init__(self, out: Any = None) -> None:
        self.out = out or (lambda line: print(line, flush=True))
        self.who = ""
        self.parts: list[str] = []

    def add(self, who: str, text: str, whole: bool = False) -> None:
        if who != self.who:
            self.flush()
            self.who = who
        if whole and self.parts and text and not text[0].isspace():
            text = " " + text
        self.parts.append(text)

    def flush(self) -> None:
        line = " ".join("".join(self.parts).split())
        if line:
            self.out(f"  {'you' if self.who == 'heard' else 'spacedive'}: {line}")
        self.who, self.parts = "", []


_TRANSCRIPT = Transcript()


def _printer(ev: dict[str, Any]) -> None:
    k = ev["type"]
    if k in ("heard", "said"):
        _TRANSCRIPT.add(k, ev.get("text") or "", bool(ev.get("whole")))
        return
    if k in ("turn_complete", "interrupted", "tool_calls", "tool_result", "barge_in", "error", "frame_error",
             "reconnecting"):
        _TRANSCRIPT.flush()
    if k == "tool_calls":
        for c in ev["calls"]:
            print(f"  → {c['name']} {c['args']}", flush=True)
    elif k == "tool_result":
        print(f"    {ev['result']}", flush=True)
    elif k == "barge_in":
        print("  ✋ barge-in", flush=True)
    elif k in ("error", "frame_error"):
        print(f"  ! {ev['message']}", flush=True)
    elif k == "reconnecting":
        print(f"  … reconnecting ({ev.get('message') or 'connection lost'}), try {ev.get('try')}", flush=True)


def host_app() -> str:
    """The app macOS asks Screen Recording for: the terminal or app that started this process."""
    term = os.environ.get("TERM_PROGRAM", "")
    names = {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code",
             "WarpTerminal": "Warp", "ghostty": "Ghostty", "WezTerm": "WezTerm"}
    if term:
        return names.get(term, term)
    exe = Path(sys.executable).resolve()
    for part in exe.parts:
        if part.endswith(".app"):
            return part[:-4]
    return "the app that runs Spacedive"


def _approver() -> None:
    """Questions before risky steps: typed in the terminal (y/N) when there is one; else the countdown pill by the
    companion (Now = yes, Cancel or running out = no). Never a dialog whose default button says yes."""
    import sys as _sys

    from spacedive import broker

    if _sys.stdin.isatty() or os.environ.get("SPACEDIVE_APPROVE") in ("all", "none"):
        return  # the broker's own default (TerminalApprover / the env choice)
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        pill = b if getattr(b, "available", False) else None
    except Exception:  # noqa: BLE001
        pill = None
    if pill is None:
        return
    approver = broker.KeyApprover(show=lambda text: print(f"  ? {text}", flush=True), hide=lambda: None,
                                  key_label="Now", countdown=pill)
    broker.use(broker.Broker(approver, broker.default_audit_path(), policy=broker.default_policy()))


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
    from spacedive.see.screen import capture_allowed

    if not capture_allowed():  # Live streams the front window: without Screen Recording it would be blind
        print(f"Live mode needs Screen Recording for {host_app()}: System Settings → Privacy & Security → "
              f"Screen & System Audio Recording, turn on {host_app()}, then start Live again.", file=sys.stderr)
        return 2
    left = minutes_left()
    if left <= 0:
        print(f"Live limit reached for today ({daily_cap():g} min). Set SPACEDIVE_LIVE_DAILY_MIN to change it.", file=sys.stderr)
        return 1
    import signal

    from spacedive import control, safety

    control.install_exit_handlers()  # a closed terminal (SIGHUP) or a kill lets go of held keys and buttons
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)  # Ctrl-C still ends the session below
    except (ValueError, OSError):
        pass
    if safety.restore():  # "pause everything" is on: Live acts on nothing
        print(f"  ■ {safety.PAUSED_LINE}", flush=True)
    _approver()
    from spacedive.live.hands import MacHands
    from spacedive.live.media import MicSource, NullPlayer, SpeakerPlayer, WindowFrames
    from spacedive.live.session import LiveSession
    from spacedive.live.tools import ToolBox
    from spacedive.see import watch

    adapter = protocol.adapter(provider)
    try:
        hands = MacHands()
    except (SystemExit, PermissionError) as e:  # Accessibility is off: say the permission line, never a traceback
        print(str(e), file=sys.stderr)
        return 2
    device = int(args.device) if args.device and args.device.isdigit() else args.device
    player = NullPlayer() if args.mute else SpeakerPlayer(adapter.out_rate)
    session = LiveSession(adapter, key, ToolBox(hands, follow_pause=True), audio=None if args.text else MicSource(device=device),
                          frames=WindowFrames(), player=player, fps=args.fps, text=args.text, on_event=_printer,
                          watcher=watch.get())
    model = getattr(adapter, "model", provider)
    print(f"Spacedive live · {provider} {model} · {session.fps:g} fps · Ctrl-C stops", flush=True)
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
        _TRANSCRIPT.flush()
        add_minutes((time.monotonic() - started) / 60)
    if m["errors"]:
        print("  ! " + "; ".join(m["errors"]), file=sys.stderr)
        return 1
    return 0
