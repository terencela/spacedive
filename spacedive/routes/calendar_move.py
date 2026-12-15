"""Move a Calendar event to another day/time exactly, through AppleScript (faster and surer than dragging).

"move the crit to tomorrow", "verschieb die Kritik auf Freitag um 15 Uhr", "move the standup by one day".
One script, written by code (no model): find the event whose title contains the words (upcoming first, then the
most recent past one, within -1..+60 days), keep its length, set start and end date. Recurring events are not
touched by script (Calendar would move the whole series): the script answers RECURRING and the caller drags
in the UI instead, where Calendar asks "this event or all future events". Not found → None (drag / click loop).
Every move goes through the broker (kind "script", the script text as detail).
"""
from __future__ import annotations

import datetime as dt
import re
import subprocess
from typing import Callable

from spacedive import broker
from spacedive.act import drag

GENERIC = r"\b(?:meeting|event|appointment|call|session|termin|besprechung|sitzung|anruf|with|mit|my|mein|meinen)\b"
CALENDAR_WORDS = re.compile(r"\b(?:calendar|kalender|meeting|event|appointment|termin|besprechung|call|crit|standup|stand-up)\b", re.I)


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def needles(source: str) -> list[str]:
    """Title words to search, most specific first: "meeting with Alex" → ["meeting with Alex", "Alex"]."""
    out = [source.strip()]
    short = " ".join(re.sub(GENERIC, " ", source, flags=re.I).split())
    if short and short.lower() != out[0].lower():
        out.append(short)
    return [n for n in out if n]


def _target_lines(when: drag.When) -> list[str]:
    """AppleScript that sets newStart from the event's own start `oldStart` (all date maths outside `tell Calendar`)."""
    if when.date is not None:
        d = when.date
        lines = ["set newStart to current date", "set day of newStart to 1",  # day 1 first: no 31 → next-month overflow
                 f"set year of newStart to {d.year}", f"set month of newStart to {d.month}", f"set day of newStart to {d.day}"]
    else:
        lines = ["set newStart to oldStart" + (f" + ({when.days} * days)" if when.days else "")]
    if when.time is not None:
        h, m = when.time
        lines.append(f"set time of newStart to ({h} * hours + {m} * minutes)")
    elif when.date is not None:
        lines.append("set time of newStart to (time of oldStart)")  # same time of day, other day
    return lines


def script(req: drag.DragRequest) -> str:
    """The AppleScript for one date move. Output: MOVED<tab>title<tab>new start | RECURRING<tab>title | NOT_FOUND."""
    assert req.when is not None
    terms = "{" + ", ".join(_q(n) for n in needles(req.source)) + "}"
    target = "\n".join("\t" + x for x in _target_lines(req.when))
    return f"""set needles to {terms}
set todayStart to current date
set time of todayStart to 0
set winStart to todayStart - (1 * days)
set winEnd to todayStart + (60 * days)
set best to missing value
set bestStart to missing value
set bestUp to false
tell application "Calendar"
	repeat with needle in needles
		repeat with c in calendars
			try
				set found to (every event of c whose summary contains (contents of needle) and start date ≥ winStart and start date < winEnd)
				repeat with ev in found
					set evStart to start date of ev
					set isUp to (evStart ≥ todayStart)
					if best is missing value or (isUp and not bestUp) or (isUp and bestUp and evStart < bestStart) or ((not isUp) and (not bestUp) and evStart > bestStart) then
						set best to contents of ev
						set bestStart to evStart
						set bestUp to isUp
					end if
				end repeat
			end try
		end repeat
		if best is not missing value then exit repeat
	end repeat
	if best is missing value then return "NOT_FOUND"
	set oldStart to start date of best
	set oldEnd to end date of best
	set evTitle to summary of best
	set rec to ""
	try
		set rec to recurrence of best
	end try
	if rec is not missing value and rec is not "" then return "RECURRING" & tab & evTitle
end tell
set dur to oldEnd - oldStart
{target.strip()}
tell application "Calendar"
	if newStart > oldStart then
		set end date of best to newStart + dur
		set start date of best to newStart
	else
		set start date of best to newStart
		set end date of best to newStart + dur
	end if
end tell
return "MOVED" & tab & evTitle & tab & (newStart as «class isot» as string)"""


def applies(req: drag.DragRequest | None, utterance: str, front: str = "") -> bool:
    """A date move of something that is (very likely) a calendar event."""
    if req is None or req.when is None or req.position:
        return False
    return front.lower() in ("calendar", "kalender") or bool(CALENDAR_WORDS.search(utterance)) or req.when.date is not None or req.when.days is not None


def _run(src: str) -> str:
    from spacedive.routes.script import run_osascript

    return run_osascript(src)


def handle(utterance: str, *, front: str | None = None, run: Callable[[str], str] = _run,
           today: dt.date | None = None) -> str | None:
    """Spoken date move → reply, or None when this is not a calendar move / the event is not found / recurring."""
    from spacedive import lang

    req = drag.parse(utterance, today)
    if front is None:
        from spacedive.routes.script import front_app_name

        front = front_app_name()
    if not applies(req, utterance, front):
        return None
    assert req is not None and req.when is not None
    src = script(req)
    label = lang.t("Termin «{s}» verschieben: {w}", 'Move event "{s}": {w}', s=req.source, w=req.when.label)
    print(f"  ⇢ calendar move (script):\n{src}")
    if not broker.get().check("script", label, app="Calendar", detail=src, route="script", key=f"Termin «{req.source}» verschieben"):
        return lang.t("Abgebrochen.", "Cancelled.")
    try:
        out = run(src).strip()
    except subprocess.TimeoutExpired:
        print("  ! calendar move: timed out")
        return None
    except Exception as e:  # noqa: BLE001
        print(f"  ! calendar move: {e}")
        return None
    return reply(out, req)


def reply(out: str, req: drag.DragRequest) -> str | None:
    from spacedive import lang

    parts = out.split("\t")
    if parts[0] != "MOVED":
        print(f"  ⇢ calendar move: {parts[0]} → dragging instead")
        return None
    title = parts[1] if len(parts) > 1 else req.source
    when = parts[2] if len(parts) > 2 else ""
    try:
        t = dt.datetime.fromisoformat(when)
        stamp = t.strftime("%a %d %b, %H:%M") if not lang.german() else t.strftime("%d.%m., %H:%M")
    except ValueError:
        stamp = req.when.label if req.when else ""
    return lang.t("Verschoben: {t} auf {w}.", "Moved {t} to {w}.", t=title, w=stamp)
