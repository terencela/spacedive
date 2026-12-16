"""Apple Notes, Reminders and Calendar through AppleScript (no extra install).

One small model call turns the spoken command into one tool call; the tool runs `osascript`.
Reading is free. Creating goes through the broker (in the default "risky" policy it runs
by itself; deleting is never offered).
"""
from __future__ import annotations

import datetime as dt
import re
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
    # Day 1 first: on 31 January, "set month to 2" alone would make it 31 February = 3 March.
    return (f"set {var} to current date\nset day of {var} to 1\nset year of {var} to {d.year}\n"
            f"set month of {var} to {d.month}\nset day of {var} to {d.day}\nset hours of {var} to {d.hour}\n"
            f"set minutes of {var} to {d.minute}\nset seconds of {var} to 0\n")


_NOT_ALLOWED_TO = re.compile(r"(?:not (?:authori[sz]ed|allowed) to send apple ?events to|"
                             r"keine berechtigung,? apple ?events an)\s+(?:„|\")?([^\".“”]+?)(?:“|\")?\s*(?:zu senden)?\s*[.(]", re.I)


def plain_error(e: BaseException, app: str = "", failed: str = "") -> str:
    """An osascript / subprocess failure as one plain sentence for the person: never the script or the command line,
    never a stack of lines. Automation refused names the app and the switch to turn on. `failed` leads any other
    failure (default "That didn't work"), followed by the first line of the reason."""
    from spacedive.lang import t

    msg = str(e)
    if isinstance(e, subprocess.TimeoutExpired):
        return (t("{app} hat nicht rechtzeitig geantwortet.", "{app} didn't answer in time.", app=app) if app
                else t("Das hat zu lange gedauert, die App hat nicht geantwortet.", "That took too long, the app didn't answer."))
    if "-1743" in msg or _NOT_ALLOWED_TO.search(msg):
        m = _NOT_ALLOWED_TO.search(msg)
        name = app or (m.group(1).strip() if m else "") or t("diese App", "this app")
        return t("macOS erlaubt Spacedive nicht, {app} zu steuern. Schalte es ein unter Systemeinstellungen › "
                 "Datenschutz & Sicherheit › Automation › Spacedive › {app}.",
                 "macOS doesn't let Spacedive control {app}. Turn it on in System Settings › Privacy & Security › "
                 "Automation › Spacedive › {app}.", app=name)
    if "(-600)" in msg or "isn't running" in msg or "is not running" in msg:
        return (t("{app} läuft nicht. Öffne es und versuch es nochmals.", "{app} isn't running. Open it and try again.",
                  app=app) if app else t("Die App läuft nicht. Öffne sie und versuch es nochmals.",
                                         "The app isn't running. Open it and try again."))
    if "(-1728)" in msg or "-1728" in msg:
        return (t("{app} hat das nicht gefunden.", "{app} couldn't find that.", app=app) if app
                else t("Das habe ich in der App nicht gefunden.", "The app couldn't find that."))
    line = next((ln.strip() for ln in msg.splitlines() if ln.strip()), "")
    line = re.sub(r"^\d+:\d+:\s*", "", line)  # "12:40: execution error: …" → the reason
    line = re.sub(r"^(?:execution error|Ausführungsfehler):\s*", "", line, flags=re.I)
    line = re.sub(r"\s*\(-?\d+\)\s*$", "", line)
    lead = failed or t("Das hat nicht geklappt", "That didn't work")
    if not line or "osascript" in line or "tell application" in line.lower() or len(line) > 160:
        return lead + "."
    return f"{lead}: {line.rstrip('.')}."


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

    tool, args = str(call.get("tool", "")), call.get("args")
    no_match = t("Das konnte ich nicht zuordnen, weder einer Notiz noch einer Erinnerung oder einem Termin.",
                 "I couldn't match that to a note, reminder or event.")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return no_match
    try:
        script, label, writes = script_for(tool, args, now.date())
    except (ValueError, KeyError, TypeError, AttributeError):
        return no_match
    if not broker.get().check("apple" if writes else "read", label, app=tool.split("_")[0], route="apple",
                              key=label_for(tool, args, "de")):
        return t("Abgebrochen.", "Cancelled.")
    try:
        out = run(script)
    except Exception as e:  # noqa: BLE001
        return plain_error(e, {"note": "Notes", "notes": "Notes", "reminder": "Reminders", "reminders": "Reminders",
                               "event": "Calendar", "events": "Calendar"}.get(tool.split("_")[0], ""))
    if writes:
        said = _done(tool, args)
    else:
        items = [x.strip() for x in out.split(",") if x.strip()]
        said = (t("Nichts gefunden.", "Nothing found.") if not items else f"{len(items)}: " + ", ".join(items[:8]) + ("…" if len(items) > 8 else ""))
    return said
