"""Any scriptable Mac app through its own AppleScript dictionary: exact, no clicking.

1. The target app: named in the command ("in Spotify …", "Musik …"), else the app in front.
2. Its dictionary (`sdef /path/App.app`) → a compact summary (commands, classes, key properties),
   cached on disk per app version.
3. A fast model writes one short AppleScript that uses only that summary.
4. Safety: the script may only talk to that app (no shell, no System Events, no keystrokes). Read-only scripts run
   directly; anything that changes, sends or deletes goes through the broker first.
5. `osascript` with a timeout. On an error: one repair with the error text, then give up → None, and the caller
   falls back to the desktop click loop.
"""
from __future__ import annotations

import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from spacedive import broker
from spacedive.coverage import App, env

SUMMARY_MAX = 7000
GENERIC_SUITES = ("standard suite", "text suite", "type definitions", "type names suite")
READ_COMMANDS = frozenset({"get", "count", "exists", "return", "log", "search"})
ALWAYS_WRITE = ("make", "delete", "duplicate", "move", "save", "close", "quit", "open", "print", "send", "empty",
                "eject", "erase", "restart", "shut down", "sleep", "log out", "set volume", "activate", "reveal", "select")
DANGER = {"delete": "löschen", "remove": "löschen", "empty": "löschen", "erase": "löschen",
          "send": "senden", "reply": "senden", "forward": "senden"}
DANGER_EN = {"löschen": "delete", "senden": "send"}  # both match the broker's RISKY words, so the risky policy asks
FORBIDDEN = [
    (re.compile(r"\bdo\s+shell\s+script\b", re.I), "no `do shell script`"),
    (re.compile(r"\bSystem Events\b", re.I), "no System Events"),
    (re.compile(r"\b(run|load|store)\s+script\b", re.I), "no run/load/store script"),
    (re.compile(r"\b(keystroke|key\s+code)\b", re.I), "no keystrokes"),
    (re.compile(r"\bdo\s+(javascript|JavaScript)\b"), "no JavaScript in pages"),
    # PowerPoint hangs on these until the timeout (real runs): pictures go in through the screen loop instead
    (re.compile(r"\bmake\s+new\s+picture\b|\buser\s+picture\b", re.I), "no `make new picture`"),
    # Raw Apple event codes reach anything (`«event sysoexec»` is do shell script); `<<…>>` is the same in ASCII.
    # Only «class isot» (a date-time text) is let through.
    (re.compile(r"(?:«|<<)\s*(?:event|data|constant|property|script)\b|(?:«|<<)\s*class\s+(?!isot\s*(?:»|>>))", re.I),
     "no raw Apple event codes"),
    (re.compile(r"\busing\s+terms\s+from\b", re.I), "no `using terms from`"),
    (re.compile(r"\buse\s+framework\b|\bcurrent\s+application\s*'s\b", re.I), "no AppleScriptObjC"),
]
# The target app must be a plain "Name": not a variable (`set t to "Terminal"` … `tell application t`), not in
# parentheses (`tell (application "Terminal")`), not built from text. Checked with quoted text blanked out, so a note
# that says "my app rocks" is fine.
APP_TARGET = re.compile(r"\btell\s*\(|\b(?:application|app)\s+(?!(?:id\s+)?\")"
                        r"(?!(?:to|of|is|as|and|or|then|else|from|in|file|files|process|processes)\b)[\w(]", re.I)
OFFICE_PREFIX = "Microsoft "
TELL = re.compile(r'\b(?:application|app)\s+(?:id\s+)?"([^"]+)"', re.I)  # every app the script names, told or not
ALIASES = {"Music": ["Musik"], "Calendar": ["Kalender"], "Contacts": ["Kontakte"], "Photos": ["Fotos"],
           "Messages": ["Nachrichten"], "Reminders": ["Erinnerungen"], "Notes": ["Notizen"], "Preview": ["Vorschau"],
           "QuickTime Player": ["QuickTime"], "System Settings": ["Systemeinstellungen"], "Mail": ["Apple Mail"]}

SYSTEM = """You write ONE short AppleScript for the Mac app "{app}" that does one spoken request (in any language).
Use only commands, classes and properties from the app's scripting dictionary below (plus plain AppleScript:
variables, repeat, if, text and date handling).
Rules:
- Exactly one `tell application "{app}"` block. Never talk to another app. No `do shell script`, no System Events,
  no keystrokes, no `run script`, no `do JavaScript`.
- Reading: the script's result is the answer, as short text (first 20 items at most, joined with ", ").
- Do only what was asked. Never delete, send or quit unless the request clearly says so.
- If the dictionary cannot do it, answer with an empty script and say why.
Answer JSON only: {{"script": "<AppleScript>", "writes": true|false, "label": "<what it does, a few words in {lang}>", "why": ""}}
`writes` is true when the script changes anything: data, files, playback, windows, settings, sending.

Dictionary of {app}:
{summary}"""

REPAIR = """The AppleScript failed. Fix it and answer in the same JSON format (empty script if it cannot work).
It may have partly run before the error: do not repeat steps that already took effect."""


# ---------- dictionary → summary ----------

def _type(el: ET.Element) -> str:
    t = el.get("type")
    if t:
        return t
    kids = [k.get("type", "") + ("[]" if k.get("list") == "yes" else "") for k in el.findall("type")]
    return "|".join(k for k in kids if k) or "any"


def _hidden(el: ET.Element) -> bool:
    return el.get("hidden") == "yes"


def parse_sdef(xml: str | bytes) -> dict[str, Any]:
    """sdef XML → {"suites": [{"name", "commands": [{name, direct, params, result, description}],
    "classes": [{name, inherits, properties: [(name, type, readonly)], elements: [type]}], "enums": {name: [values]}}]}."""
    if isinstance(xml, str):
        xml = xml.encode()
    xml = re.sub(rb"<!DOCTYPE[^>]*>", b"", xml, count=1)
    root = ET.fromstring(xml)
    suites = []
    for s in root.iter("suite"):
        if _hidden(s):
            continue
        cmds, classes, enums = [], [], {}
        for c in s.findall("command"):
            if _hidden(c):
                continue
            d = c.find("direct-parameter")
            r = c.find("result")
            cmds.append({
                "name": c.get("name", ""), "description": (c.get("description") or "")[:80],
                "direct": None if d is None else (_type(d) + ("?" if d.get("optional") == "yes" else "")),
                "params": [(p.get("name", ""), _type(p), p.get("optional") == "yes") for p in c.findall("parameter") if not _hidden(p)],
                "result": None if r is None else _type(r),
            })
        for c in list(s.findall("class")) + list(s.findall("class-extension")):
            if _hidden(c):
                continue
            classes.append({
                "name": c.get("name") or c.get("extends", ""), "extends": c.tag == "class-extension",
                "inherits": c.get("inherits", ""), "description": (c.get("description") or "")[:80],
                "properties": [(p.get("name", ""), _type(p), p.get("access") == "r") for p in c.findall("property") if not _hidden(p)],
                "elements": [e.get("type", "") for e in c.findall("element") if not _hidden(e)],
            })
        for e in s.findall("enumeration"):
            if not _hidden(e):
                enums[e.get("name", "")] = [x.get("name", "") for x in e.findall("enumerator") if not _hidden(x)]
        suites.append({"name": s.get("name", ""), "commands": cmds, "classes": classes, "enums": enums})
    return {"suites": suites}


def command_names(d: dict[str, Any]) -> list[str]:
    return sorted({c["name"] for s in d["suites"] for c in s["commands"] if c["name"]})


def _cmd_line(c: dict[str, Any]) -> str:
    parts = [c["name"]]
    if c["direct"]:
        parts.append(f"<{c['direct']}>")
    parts += [f"[{n}: {t}]" if opt else f"{n}: {t}" for n, t, opt in c["params"]]
    out = " ".join(parts) + (f" → {c['result']}" if c["result"] else "")
    return out + (f"  -- {c['description']}" if c["description"] else "")


def _class_line(c: dict[str, Any], max_props: int = 30) -> str:
    props = ", ".join(f"{n}({t}{',ro' if ro else ''})" for n, t, ro in c["properties"][:max_props])
    more = f", +{len(c['properties']) - max_props} more" if len(c["properties"]) > max_props else ""
    head = f"class {c['name']}" + (f" < {c['inherits']}" if c["inherits"] else "") + (" (extension)" if c["extends"] else "")
    els = f"; elements: {', '.join(c['elements'][:15])}" if c["elements"] else ""
    return f"{head}: {props}{more}{els}" + (f"  -- {c['description']}" if c["description"] else "")


def summary_items(d: dict[str, Any]) -> list[str]:
    """One line per command / class / enum. App suites first, the generic Standard/Text suites short and last."""
    own = [s for s in d["suites"] if s["name"].lower() not in GENERIC_SUITES]
    generic = [s for s in d["suites"] if s["name"].lower() in GENERIC_SUITES]
    items: list[str] = []
    app_cls = [c for s in d["suites"] for c in s["classes"] if c["name"] == "application"]
    items += [_class_line(c) for c in app_cls]
    for s in own:
        items += [_cmd_line(c) for c in s["commands"]]
        items += [_class_line(c) for c in s["classes"] if c["name"] != "application"]
        items += [f"enum {n}: {' | '.join(v)}" for n, v in s["enums"].items()]
    if generic:
        names = sorted({c["name"] for s in generic for c in s["commands"]})
        if names:
            items.append("standard commands: " + ", ".join(names))
        items += [_class_line(c, 12) for s in generic for c in s["classes"] if c["name"] in ("window", "document")]
    return items


def summarize(items: list[str], utterance: str = "", limit: int = SUMMARY_MAX) -> str:
    """Fit the items into `limit` characters. Big dictionaries (Excel, Word …) keep the lines that share words with
    the request, then the rest in dictionary order."""
    text = "\n".join(items)
    if len(text) <= limit:
        return text
    words = {w for w in re.findall(r"[a-zäöü]{3,}", utterance.lower())}

    def score(i: int) -> tuple[int, int]:
        line = items[i].lower()
        hit = sum(1 for w in words if w in line)
        return (0 if i == 0 else 1, -hit) if hit else (0 if i == 0 else 2, 0)

    order = sorted(range(len(items)), key=lambda i: (*score(i), i))
    keep, used = [], 0
    for i in order:
        if used + len(items[i]) + 1 > limit:
            continue
        keep.append(i)
        used += len(items[i]) + 1
    return "\n".join(items[i] for i in sorted(keep)) + "\n(…dictionary shortened)"


# ---------- cache ----------

def cache_dir() -> Path:
    from spacedive import config

    return Path(env("SCRIPT_CACHE", str(config.DATA / "cache" / "sdef")))


def _cache_key(app: App) -> str:
    try:
        mtime = int((Path(app.path) / "Contents" / "Info.plist").stat().st_mtime)
    except OSError:
        mtime = 0
    return f"{app.version}|{mtime}"


def run_sdef(path: str) -> str:
    r = subprocess.run(["sdef", path], capture_output=True, timeout=30)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError((r.stderr or b"").decode(errors="replace").strip()[:200] or "sdef failed")
    return r.stdout.decode("utf-8", errors="replace")


def dictionary(app: App, *, sdef: Callable[[str], str] = run_sdef) -> dict[str, Any]:
    """{"items": [...], "commands": [...]} for one app, from the disk cache if the app version did not change."""
    f = cache_dir() / f"{re.sub(r'[^A-Za-z0-9._-]', '_', app.bundle_id or app.name)}.json"
    key = _cache_key(app)
    try:
        hit = json.loads(f.read_text())
        if hit.get("key") == key:
            return hit
    except (OSError, ValueError):
        pass
    d = parse_sdef(sdef(app.path))
    out = {"key": key, "app": app.name, "items": summary_items(d), "commands": command_names(d),
           "properties": property_names(d)}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out, ensure_ascii=False))
    return out


# ---------- safety ----------

_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
_SET = re.compile(r"\bset\s+(.+?)\s+to\b", re.I)
_LOCAL_SET = re.compile(r"^(?:(?:end|beginning|rest) of \w+|applescript's .+|text item delimiters)$")  # lists, AppleScript itself


def problems(script: str, app: str) -> str:
    """Empty when the script only talks to `app` and uses nothing forbidden, else the reason."""
    for rx, why in FORBIDDEN:
        if rx.search(script):
            return why
    if APP_TARGET.search(_STRING.sub('""', script)):
        return "the app must be named in quotes"
    others = {t for t in TELL.findall(script) if t.lower() != app.lower()}
    if others:
        return f"talks to another app ({', '.join(sorted(others))})"
    return ""


def writes(script: str, commands: list[str], properties: list[str] = ()) -> list[str]:
    """What in the script changes something (empty = read-only). Text in quotes is ignored, so "delete" inside a
    note title does not count. `set x to …` is a local variable; `set <property> [of …] to …` is a change."""
    code = _STRING.sub('""', script).lower()
    found = [c for c in list(commands) + list(ALWAYS_WRITE)
             if c.lower() not in READ_COMMANDS and re.search(rf"\b{re.escape(c.lower())}\b", code)]
    if re.search(r"(?:«|<<)\s*event\b", code):  # a raw Apple event can do anything: never "read-only"
        found.append("raw event")
    props = {p.lower() for p in properties}
    for m in _SET.finditer(code):
        t = m.group(1).strip()
        if _LOCAL_SET.match(t):
            continue
        if " " in t or "'s" in t or t in props:
            found.append("set property")
    return sorted(set(found))


def property_names(d: dict[str, Any]) -> list[str]:
    return sorted({p[0] for s in d["suites"] for c in s["classes"] for p in c["properties"] if p[0]})


# ---------- model ----------

def fast_chat(system: str, user: Any, *, max_tokens: int = 900) -> dict[str, Any]:
    """The script writer: openai/gpt-6-luna with reasoning off by default (1-2 s). SPACEDIVE_SCRIPT_MODEL and
    SPACEDIVE_SCRIPT_REASONING override it ("default" = send no reasoning setting)."""
    import httpx

    from spacedive import local
    from spacedive.brain import llm

    body: dict[str, Any] = {
        "model": llm.pick_model(env("SCRIPT_MODEL", "openai/gpt-6-luna")),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user if isinstance(user, str) else json.dumps(user, ensure_ascii=False)}],
        "temperature": 0, "max_tokens": max_tokens, "response_format": {"type": "json_object"},
    }
    effort = env("SCRIPT_REASONING", "none")
    if effort != "default" and not local.enabled():
        body["reasoning"] = {"effort": effort}
    with httpx.Client(timeout=120 if local.enabled() else 45) as c:
        r = c.post(f"{llm.base()}/chat/completions", headers={"Authorization": f"Bearer {llm.key()}"}, json=body)
        r.raise_for_status()
        return llm.parse_json(r.json()["choices"][0]["message"]["content"])


def is_office(app: str) -> bool:
    return (app or "").startswith(OFFICE_PREFIX)


def timeout_for(app: str = "") -> float:
    """Seconds a script may run: Office apps 2–8 s (SPACEDIVE_OFFICE_TIMEOUT, default 6): an Office app that hangs
    must not hold a spoken command for a minute; the screen loop takes over. Other apps SPACEDIVE_SCRIPT_TIMEOUT (15)."""
    return float(env("SCRIPT_TIMEOUT", "15"))


def with_timeout(script: str, seconds: float) -> str:
    """Wrap the script in AppleScript's own `with timeout`, so a busy app answers with an error instead of a kill."""
    return f"with timeout of {max(1, int(seconds) - 1)} seconds\n{script}\nend timeout"


def run_osascript(script: str, timeout: float | None = None) -> str:
    timeout = timeout if timeout is not None else float(env("SCRIPT_TIMEOUT", "15"))
    r = subprocess.run(["osascript", "-"], input=script, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:300] or "AppleScript failed")
    return r.stdout.strip()


# ---------- target app ----------

def _names(app: App) -> list[str]:
    out = [app.name]
    if app.name.startswith("Microsoft "):
        out.append(app.name[len("Microsoft "):])
    return out + ALIASES.get(app.name, [])


# App names that are everyday words: "add up these numbers in Excel" is not the Numbers app, "write my meeting notes
# in Word" not Notes. They count only capitalised ("Notes", "Musik lauter") or right after in/im/with/mit.
COMMON_WORD_APPS = frozenset({"notes", "numbers", "music", "mail", "photos", "pages", "maps", "books", "news", "home",
                              "clock", "notizen", "musik", "fotos"})
_INTO = re.compile(r"(?:^|[\s,])(?:in|im|with|mit)\s+(?:the\s+|der\s+|dem\s+|die\s+)?$", re.I)


def named_app(utterance: str, apps: list[App]) -> App | None:
    """The app named in the command. A name after in/im/with/mit wins ("add up these numbers in Excel" → Excel), else
    the last app named. A longer name holds the shorter ("Microsoft Word", not "Word")."""
    hits: list[tuple[int, int, bool, App]] = []  # start, end, after in/with, app
    for a in apps:
        for n in _names(a):
            for m in re.finditer(rf"(?<![\w-]){re.escape(n)}(?![\w])", utterance, re.I):
                into = bool(_INTO.search(utterance[:m.start()]))
                if n.casefold() in COMMON_WORD_APPS and not (into or m.group(0)[:1].isupper()):
                    continue
                hits.append((m.start(), m.end(), into, a))
    hits = [h for h in hits if not any(o[0] <= h[0] and h[1] <= o[1] and o[1] - o[0] > h[1] - h[0] for o in hits)]
    if not hits:
        return None
    return max([h for h in hits if h[2]] or hits, key=lambda h: h[0])[3]


def front_app_name(utterance: str = "") -> str:
    """The app in front, never Spacedive's own windows, and not the terminal when the command is about Office
    (real run: "make the bullet text on slide 2 28 point" targeted cmux)."""
    try:
        from spacedive.act import actions

        return actions.frontmost_app() or ""
    except Exception:  # noqa: BLE001
        return ""


def target(utterance: str, apps: list[App], front: str = "") -> App | None:
    a = named_app(utterance, apps)
    if a:
        return a
    return next((x for x in apps if front and front.lower() in (x.name.lower(), *(n.lower() for n in _names(x)))), None)


def scriptable_apps() -> list[App]:
    from spacedive import coverage

    return [a for a in coverage.installed() if a.scriptable]


# ---------- the route ----------

def _say(out: str) -> str:
    from spacedive.lang import t

    out = out.strip()
    if not out:
        return t("Nichts gefunden.", "Nothing found.")
    items = [x.strip() for x in out.split(", ")]
    if len(items) > 8:
        return f"{len(items)}: " + ", ".join(items[:8]) + " …"
    return out[:400]


def handle(utterance: str, *, app: App | None = None, apps: list[App] | None = None, front: str | None = None,
           chat: Callable[..., dict[str, Any]] | None = None, run: Callable[[str], str] = run_osascript,
           sdef: Callable[[str], str] = run_sdef) -> str | None:
    """Spoken command → one AppleScript in the target app. None = cannot do it here (caller uses the click loop)."""
    chat = chat or fast_chat
    if app is None:
        pool = apps if apps is not None else scriptable_apps()
        app = target(utterance, pool, front_app_name(utterance) if front is None else front)
    if app is None or not app.scriptable:
        print("  ⇢ script: no scriptable target app")
        return None
    try:
        d = dictionary(app, sdef=sdef)
    except Exception as e:  # noqa: BLE001
        print(f"  ! script: sdef {app.name}: {e}")
        return None
    from spacedive import lang

    system = SYSTEM.format(app=app.name, summary=summarize(d["items"], utterance), lang=lang.say_in())
    user: dict[str, Any] = {"request": utterance}
    for attempt in range(2):
        try:
            plan = chat(system, user, max_tokens=900)
        except Exception as e:  # noqa: BLE001
            print(f"  ! script: model {e}")
            return None
        script = str(plan.get("script") or "").strip()
        if not script:
            print(f"  ⇢ script: {app.name} cannot do it ({plan.get('why', '')}) → the screen loop")
            return None
        bad = problems(script, app.name)
        changed = writes(script, d["commands"], d.get("properties", []))
        is_write = bool(plan.get("writes")) or bool(changed)
        label = str(plan.get("label") or lang.t("{a} steuern", "Control {a}", a=app.name)).replace("ß", "ss")[:80]
        print(f"  ⇢ script {app.name} ({'write: ' + ', '.join(changed) if is_write else 'read'}):\n{script}")
        if bad:
            err = f"not allowed: {bad}"
        else:
            if is_write:
                danger = sorted({DANGER[c] if lang.german() else DANGER_EN[DANGER[c]] for c in changed if c in DANGER})
                if not broker.get().check("script", label + (f" ({', '.join(danger)})" if danger else ""),
                                          app=app.name, detail=script, route="script"):
                    return lang.t("Abgebrochen.", "Cancelled.")
            else:
                broker.get().check("read", label, app=app.name, route="script")
            try:
                if is_office(app.name) and run is run_osascript:
                    secs = timeout_for(app.name)
                    out = run_osascript(with_timeout(script, secs), timeout=secs)
                else:
                    out = run(script)
                if plan.get("writes") or (is_write and not out.strip()):
                    return lang.t("Erledigt: {l}.", "Done: {l}.", l=label)
                return _say(out)
            except subprocess.TimeoutExpired:
                print(f"  ! script: {app.name} timed out → the screen loop")
                return None
            except Exception as e:  # noqa: BLE001
                err = str(e)
                if "-1712" in err or "timed out" in err.lower():  # AppleScript's own timeout: the app is busy
                    print(f"  ! script: {app.name} timed out → the screen loop")
                    return None
        print(f"  ! script attempt {attempt + 1}: {err}")
        user = {"request": utterance, "script": script, "error": err[:400], "note": REPAIR}
    return None
