"""Apple Notes, Reminders and Calendar through AppleScript (no extra install).

One small model call turns the spoken command into one tool call; the tool runs `osascript`.
Reading is free. Creating goes through the broker (in the default "risky" policy it runs
by itself; deleting is never offered).
"""
from __future__ import annotations

import datetime as dt
import subprocess
from typing import Any, Callable

from spacedive import broker
from spacedive.brain import llm

SYSTEM = """Turn one spoken command (in any language) into exactly one tool call for Apple apps on a Mac.
Tools:
- note_create {{"title": str, "body": str}}
- notes_search {{"query": str}}
- reminder_create {{"title": str, "due": "YYYY-MM-DD HH:MM" or "", "list": str or ""}}
- reminders_list {{"list": str or ""}}
- event_create {{"title": str, "start": "YYYY-MM-DD HH:MM", "minutes": int, "calendar": str or ""}}
- events_list {{"day": "YYYY-MM-DD"}}
Now is {now} ({weekday}). Resolve "morgen", "Freitag", "in 2 Stunden" to absolute times. Default event length 60.
{memory}
Answer JSON only: {{"tool": "<name>", "args": {{...}}}}"""


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _date_script(var: str, stamp: str) -> str:
    d = dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    return (f"set {var} to current date\nset year of {var} to {d.year}\nset month of {var} to {d.month}\n"
            f"set day of {var} to {d.day}\nset hours of {var} to {d.hour}\nset minutes of {var} to {d.minute}\nset seconds of {var} to 0\n")


def script_for(tool: str, a: dict[str, Any], today: dt.date | None = None) -> tuple[str, str, bool]:
    """Returns (AppleScript, label for the broker in the current language, writes?)."""
    if tool == "note_create":
        body = f"<h1>{a.get('title', '')}</h1><p>{a.get('body', '')}</p>"
        return f'tell application "Notes" to make new note with properties {{body:{_q(body)}}}', label_for(tool, a), True
    if tool == "notes_search":
        return (f'tell application "Notes" to get name of (notes whose name contains {_q(a.get("query", ""))} or plaintext contains {_q(a.get("query", ""))})',
                label_for(tool, a), False)
    if tool == "reminder_create":
        target = f'list {_q(a["list"])}' if a.get("list") else "default list"
        due = a.get("due") or ""
        pre = _date_script("d", due) if due else ""
        props = f"{{name:{_q(a.get('title', ''))}" + (", due date:d" if due else "") + "}"
        return (f'{pre}tell application "Reminders" to make new reminder at end of {target} with properties {props}',
                label_for(tool, a), True)
    if tool == "reminders_list":
        target = f'list {_q(a["list"])}' if a.get("list") else "default list"
        return f'tell application "Reminders" to get name of (reminders of {target} whose completed is false)', label_for(tool, a), False
    if tool == "event_create":
        cal = f'calendar {_q(a["calendar"])}' if a.get("calendar") else "first calendar whose writable is true"
        mins = int(a.get("minutes") or 60)
        return (_date_script("s", a["start"]) + f"set e to s + ({mins} * minutes)\n"
                f'tell application "Calendar" to tell ({cal}) to make new event with properties {{summary:{_q(a.get("title", ""))}, start date:s, end date:e}}',
                label_for(tool, a), True)
    if tool == "events_list":
        day = a.get("day") or (today or dt.date.today()).isoformat()
        return (_date_script("s", f"{day} 00:00") + "set e to s + (1 * days)\n"
                'tell application "Calendar" to get summary of (every event of every calendar whose start date ≥ s and start date < e)',
                label_for(tool, a), False)
    raise ValueError(f"unknown tool {tool}")


def label_for(tool: str, a: dict[str, Any], code: str | None = None) -> str:
    """What the approval asks and the reply names. German is also the key "Always allow" remembers (code="de")."""
    from spacedive import lang

    title = a.get("title", "")
    de = {"note_create": f"Notiz «{title}» anlegen", "notes_search": "Notizen suchen",
          "reminder_create": f"Erinnerung «{title}» anlegen", "reminders_list": "Erinnerungen lesen",
          "event_create": f"Termin «{title}» am {a.get('start', '')} eintragen", "events_list": "Termine lesen"}
    code = code or lang.current()
    if code == "de":
        return de[tool]
    en = {"note_create": 'Create note "{title}"', "notes_search": "Search notes",
          "reminder_create": 'Create reminder "{title}"', "reminders_list": "Read reminders",
          "event_create": 'Add event "{title}" on {start}', "events_list": "Read events"}
    return lang.tr(en[tool], code, title=title, start=a.get("start", ""))  # English, or translated (fr, it, …)


def _done(tool: str, a: dict[str, Any]) -> str:
    from spacedive import lang

    if lang.german():
        return "Erledigt: " + label_for(tool, a, "de").replace(" anlegen", "").replace(" eintragen", "") + "."
    done = {"note_create": 'Done: note "{title}" created.', "reminder_create": 'Done: reminder "{title}" created.',
            "event_create": 'Done: event "{title}" added for {start}.'}.get(tool, "Done.")
    return lang.tr(done, title=a.get("title", ""), start=a.get("start", ""))


def run_osascript(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:200] or "AppleScript failed")
    return r.stdout.strip()


def handle(utterance: str, *, chat: Callable[..., dict[str, Any]] = llm.chat_json,
           run: Callable[[str], str] = run_osascript, now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now()
    call = chat(SYSTEM.format(now=now.strftime("%Y-%m-%d %H:%M"), weekday=now.strftime("%A"), memory=""),
                utterance, max_tokens=300)
    from spacedive.lang import t

    tool, args = str(call.get("tool", "")), call.get("args") or {}
    try:
        script, label, writes = script_for(tool, args, now.date())
    except (ValueError, KeyError) as e:
        return t("Das konnte ich nicht zuordnen ({e}).", "I couldn't match that to a note, reminder or event ({e}).", e=e)
    if not broker.get().check("apple" if writes else "read", label, app=tool.split("_")[0], route="apple",
                              key=label_for(tool, args, "de")):
        return t("Abgebrochen.", "Cancelled.")
    try:
        out = run(script)
    except Exception as e:  # noqa: BLE001
        return t("Das hat nicht geklappt: {e}", "That didn't work: {e}", e=e)
    if writes:
        said = _done(tool, args)
    else:
        items = [x.strip() for x in out.split(",") if x.strip()]
        said = (t("Nichts gefunden.", "Nothing found.") if not items else f"{len(items)}: " + ", ".join(items[:8]) + ("…" if len(items) > 8 else ""))
    return said
