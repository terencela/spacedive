"""Spoken rules: "whenever I open Slack, mute notifications", "when I say focus, close Twitter and start a 25-minute
timer", "when I clap twice, open Notes", "immer wenn ich Mail öffne, …".

A rule is a trigger and a goal. Triggers:
  - phrase: the person says (or types) exactly these words to Spacedive;
  - app: an app is opened or comes to the front;
  - sound: a clap (any), a single clap, or a double clap (spacedive/voice/claps.py; a loud finger snap counts as a clap);
The goal is run as if the person had said it: the same task path, so every risky step still asks first.

Making a rule asks first: Spacedive repeats it and waits for "yes" (60 s). Rules are kept in rules.json in
Spacedive's data folder in Application Support, never in Documents. By voice: "what rules do I have", "delete the
Slack rule", "pause rules", "resume rules", "listen for claps", "stop listening for claps". In the terminal:
`spacedive rules [list | delete N|TEXT | pause [N|TEXT] | resume [N|TEXT] | claps on|off|auto]`.

Which rule wins: for one event only one rule runs. The more specific trigger wins (a double clap picks a "clap twice"
rule over a "when I clap" rule), then the newer rule. Saving a rule for a trigger that already has one replaces the
older rule, and the confirmation says so.

Guards: a rule's goal is never matched against phrase rules again, and no app or sound rule fires while a task runs
or for SETTLE_S after one (so a rule that opens an app cannot set off itself or another rule in a loop); a rule
waits COOLDOWN_S[kind] before it can fire again; an event fires at most once; more than MAX_PER_MINUTE firings in a
minute hold all rules for HOLD_S.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

PENDING_S = 60.0          # a rule waiting for "yes" is dropped after this long
SETTLE_S = 3.0            # app and sound rules stay quiet this long after a task (also a rule's own task) ends
COOLDOWN_S = {"phrase": 2.0, "app": 10.0, "sound": 2.0}
MAX_PER_MINUTE = 6
HOLD_S = 60.0
POLL_S = 0.5              # how often the front app and rules.json are looked at while rules are on

KINDS = ("phrase", "app", "sound")


# ---------------------------------------------------------------- storage

def data_dir() -> Path:
    """Spacedive's own data folder in Application Support (the app's SPACEDIVE_HOME), never one in Documents."""
    support = Path.home() / "Library" / "Application Support" / "Spacedive"
    home = os.environ.get("SPACEDIVE_HOME") or os.environ.get("AUTODO_HOME") or os.environ.get("SPACEDIVE_HOME")
    if not home:
        return support
    p = Path(home).expanduser()
    try:
        if p.resolve().is_relative_to((Path.home() / "Documents").resolve()):
            return support
    except OSError:
        return support
    return p


def path() -> Path:
    if os.environ.get("SPACEDIVE_RULES"):
        return Path(os.environ["SPACEDIVE_RULES"])
    return data_dir() / "rules.json"


@dataclass
class Rule:
    id: str
    kind: str              # phrase | app | sound
    value: str             # the words, the app's name, or "clap"
    goal: str
    count: int = 0         # sound: 0 any clap, 1 a single clap, 2 a double clap
    enabled: bool = True
    said: str = ""         # the sentence that made it
    created: float = field(default_factory=time.time)
    revision: int = 0

    @property
    def specificity(self) -> int:
        return 1 if self.kind == "sound" and self.count else 0

    def same_trigger(self, other: "Rule") -> bool:
        return self.kind == other.kind and _key(self.value) == _key(other.value) and self.count == other.count


@dataclass
class State:
    rules: list[Rule] = field(default_factory=list)
    paused: bool = False
    claps: str = "auto"    # auto: listen while a clap rule is on; on: listen; off: never
    pending: dict[str, Any] | None = None

    def next_id(self) -> str:
        used = {r.id for r in self.rules}
        n = 1
        while str(n) in used:
            n += 1
        return str(n)

    def next_revision(self) -> int:
        return max((r.revision for r in self.rules), default=0) + 1


def load(p: Path | None = None) -> State:
    p = p or path()
    try:
        raw = json.loads(p.read_text())
    except (OSError, ValueError):
        return State()
    if not isinstance(raw, dict):
        return State()
    rules = []
    for r in raw.get("rules") or []:
        try:
            rule = Rule(**{k: v for k, v in r.items() if k in Rule.__dataclass_fields__})
        except TypeError:
            continue
        if rule.kind in KINDS and rule.goal.strip():
            rules.append(rule)
    claps = raw.get("claps") if raw.get("claps") in ("auto", "on", "off") else "auto"
    pending = raw.get("pending") if isinstance(raw.get("pending"), dict) else None
    return State(rules, bool(raw.get("paused")), claps, pending)


def save(st: State, p: Path | None = None) -> None:
    p = p or path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    data = {"version": 1, "paused": st.paused, "claps": st.claps, "rules": [asdict(r) for r in st.rules]}
    if st.pending:
        data["pending"] = st.pending
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, p)


_LOCK = threading.Lock()


@contextlib.contextmanager
def changing():
    """Read-change-write of rules.json by one thread and one process at a time (the app, the terminal)."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(p.with_name(p.name + ".lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            st = load(p)
            yield st
            save(st, p)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


# ---------------------------------------------------------------- words

def _key(text: str) -> str:
    """Words compared without case, punctuation or extra spaces."""
    s = re.sub(r"[\"“”„‚‘’'«».,!?;:()\[\]]", " ", str(text or "").casefold())
    return " ".join(s.replace("-", " ").split())


def _clean_goal(text: str) -> str:
    g = " ".join(str(text or "").split()).strip(" ,;:-")
    g = re.sub(r"^(?:then|and then|please|dann|bitte|und dann)\s+", "", g, flags=re.I)
    g = re.sub(r"\s+(?:please|bitte)$", "", g, flags=re.I)
    return g.rstrip(" .!")


_QUOTE_OPEN = "\"“„‚‘'«"
_QUOTE_CLOSE = "\"”“‘’'»"
_ONCE = r"once|one\s+time|a\s+single\s+time|einmal|ein\s+mal"
_TWICE = r"twice|two\s+times|2\s+times|double|zweimal|zwei\s+mal|2\s*mal|doppelt"

# The command verbs a goal starts with, when there is no comma to show where the trigger ends.
_GOAL_VERBS = (
    "open|close|quit|start|stop|mute|unmute|turn|switch|set|play|pause|show|hide|send|write|create|make|add|go|take|"
    "read|tell|put|move|start|launch|search|find|call|remind|lock|dim|raise|lower|silence|enable|disable|clear|empty|"
    "minimize|maximize|copy|paste|save|run|join|leave|post|check|"
    "öffne|schliess|schließ|schliesse|schließe|starte|stoppe|beende|schalte|schalt|mach|mache|zeig|zeige|spiel|"
    "spiele|sende|schreib|schreibe|erstelle|setz|setze|geh|gehe|nimm|lies|stell|stelle|leg|lege|such|suche|ruf|"
    "erinnere|sperre|speichere|kopiere|füge|pausiere|aktiviere|deaktiviere|leere")
_GOAL_START = re.compile(rf"^(?:{_GOAL_VERBS})\b", re.I)


def _split_free(rest: str) -> tuple[str, str] | None:
    """"focus close Twitter" → ("focus", "close Twitter"): the trigger words end where a command verb starts."""
    words = rest.split()
    for i in range(1, len(words)):
        if _GOAL_START.match(" ".join(words[i:])):
            return " ".join(words[:i]), " ".join(words[i:])
    return None


def _split_sep(rest: str) -> tuple[str, str] | None:
    m = re.match(r"^(.+?)\s*(?:,|;|:|\s-\s|\s+then\b|\s+dann\b)\s*(.+)$", rest, re.I)
    return (m.group(1).strip(), m.group(2).strip()) if m else None


def _quoted(rest: str) -> tuple[str, str] | None:
    """'"focus", close Twitter' / '„Fokus“ sage, …' → the quoted words and what follows them."""
    if not rest or rest[0] not in _QUOTE_OPEN:
        return None
    m = re.match(rf"^[{_QUOTE_OPEN}](.+?)[{_QUOTE_CLOSE}](.*)$", rest)
    return (m.group(1).strip(), m.group(2).strip()) if m else None


# English: the trigger after "when(ever) I / every time I / each time I / if I".
_LEAD_EN = re.compile(
    r"^(?:(?:from\s+now\s+on|new\s+rule|add\s+a\s+rule|make\s+a\s+rule|remember|rule)\s*[:,]?\s*)?"
    r"(?:whenever|every\s*time|each\s+time|any\s*time|when|if)\s+i(?:'m|\s+am)?\s+(?P<cond>.+)$", re.I | re.S)
_ON_SOUND = re.compile(r"^(?:on|at|after)\s+(?:a\s+|one\s+|every\s+)?(?P<cond>(?:double|single)[\s-]+(?:clap|snap).*|"
                       r"(?:clap|snap).*)$", re.I | re.S)
_TAIL_EN = re.compile(r"^(?P<goal>.+?)[\s,]+(?:whenever|every\s*time|each\s+time|any\s*time|when)\s+i\s+(?P<cond>.+)$",
                      re.I | re.S)
_LEAD_DE = re.compile(
    r"^(?:(?:ab\s+jetzt|von\s+jetzt\s+an|ab\s+sofort|neue\s+regel|merk\s+dir|regel)\s*[:,]?\s*)?"
    r"(?:immer\s+wenn|jedes\s*mal\s*,?\s*wenn|wann\s*immer|sobald|wenn)\s+ich\s+(?P<cond>.+)$", re.I | re.S)
_TAIL_DE = re.compile(r"^(?P<goal>.+?)[\s,]+(?:immer\s+wenn|jedes\s*mal\s*,?\s*wenn|sobald|wenn)\s+ich\s+(?P<cond>.+)$",
                      re.I | re.S)

_SOUND_EN = re.compile(
    rf"^(?:(?:do|make)\s+a\s+)?(?:(?P<pre>double|single)[\s-]+)?(?:clap|snap)(?:s|ping)?"
    rf"(?:\s+(?:my\s+)?(?:hands|fingers))?(?:\s+(?P<n>{_ONCE}|{_TWICE}))?(?=$|[\s,;:.]|\s*-)", re.I)
_SOUND_DE = re.compile(
    rf"^(?:(?P<n>{_ONCE}|{_TWICE})\s+)?(?:in\s+die\s+hände\s+)?(?:klatsche|klatsch|schnipse|schnippe|schnipp)"
    rf"(?=$|[\s,;:.])", re.I)
_PHRASE_EN = re.compile(r"^(?:say|type|tell\s+you)\s+(?P<rest>.+)$", re.I | re.S)
_PHRASE_DE_END = re.compile(r"^(?P<p>.+?)\s+(?:sage|sag|tippe|schreibe)(?P<rest>(?:\s*[,;:].*|\s+dann\b.*|)$)", re.I | re.S)
_PHRASE_DE_START = re.compile(r"^(?:sage|sag|tippe|schreibe)\s+(?P<rest>.+)$", re.I | re.S)
_APP_EN = re.compile(r"^(?:open|launch|start(?:\s+up)?|switch\s+(?:over\s+)?to|go\s+(?:in)?to|bring\s+up|use|activate|"
                     r"(?:am\s+)?in|get\s+to|come\s+back\s+to|return\s+to)\s+(?P<rest>.+)$", re.I | re.S)
_APP_DE = re.compile(r"^(?:(?:zu|in|nach)\s+)?(?P<app>.+?)\s+(?:öffne|oeffne|aufmache|aufmach|starte|aufrufe|wechsle|"
                     r"wechsel|benutze|nutze|gehe|geh|komme)(?P<rest>(?:\s*[,;:].*|\s+dann\b.*|)$)", re.I | re.S)


def _count(word: str | None) -> int:
    if not word:
        return 0
    w = word.lower()
    if re.fullmatch(_TWICE, w, re.I) or w in ("double",):
        return 2
    if re.fullmatch(_ONCE, w, re.I) or w in ("single",):
        return 1
    return 0


def _app_name(raw: str, apps: list[str] | None) -> str | None:
    """The installed app the words name (its own spelling), or the words themselves when they look like a name."""
    name = raw.strip(" .,'\"“”").removesuffix(".app")
    name = re.sub(r"^(?:the\s+)?", "", name, flags=re.I)
    name = re.sub(r"\s+app$", "", name, flags=re.I)
    if not name or len(name) > 40:
        return None
    for a in apps or []:
        if a.casefold() == name.casefold():
            return a
    if apps:
        hits = [a for a in apps if a.casefold().startswith(name.casefold() + " ")]
        if len(hits) == 1:
            return hits[0]
    return name if len(name.split()) <= 3 else None


def _app_prefix(rest: str, apps: list[str] | None) -> tuple[str, str] | None:
    """"slack mute notifications" → ("Slack", "mute notifications") using the installed apps (longest name first)."""
    low = rest.casefold()
    for a in sorted(apps or [], key=len, reverse=True):
        if low.startswith(a.casefold() + " ") and len(a) >= 2:
            return a, rest[len(a):].strip()
    return None


def _cond_en(cond: str, goal: str | None, apps: list[str] | None) -> tuple[str, str, int, str] | None:
    """(kind, value, count, goal) from the English words after "when I". `goal` is set for the tail form."""
    m = _SOUND_EN.match(cond)
    if m:
        rest = cond[m.end():].strip()
        n = _count(m.group("n")) or _count(m.group("pre"))
        if goal is None:
            goal = _strip_lead_sep(rest)
        elif rest.strip(" .!"):
            return None
        return ("sound", "clap", n, goal) if goal else None
    m = _PHRASE_EN.match(cond)
    if m:
        rest = m.group("rest").strip()
        q = _quoted(rest)
        if q:
            phrase, after = q
            if goal is None:
                goal = _strip_lead_sep(after)
            elif after.strip(" .!"):
                return None
        elif goal is not None:
            phrase = rest
        else:
            parts = _split_sep(rest) or _split_free(rest)
            if not parts:
                return None
            phrase, goal = parts
        phrase = phrase.strip(" .,!\"'“”")
        if not phrase or len(phrase.split()) > 6 or not goal:
            return None
        return "phrase", phrase, 0, goal
    m = _APP_EN.match(cond)
    if m:
        rest = m.group("rest").strip()
        if goal is not None:
            app = _app_name(rest, apps)
            return ("app", app, 0, goal) if app else None
        parts = _split_sep(rest)
        if parts:
            app = _app_name(parts[0], apps)
            return ("app", app, 0, parts[1]) if app else None
        known = _app_prefix(rest, apps)
        if known:
            return "app", known[0], 0, known[1]
        return None
    return None


def _cond_de(cond: str, goal: str | None, apps: list[str] | None) -> tuple[str, str, int, str] | None:
    m = _SOUND_DE.match(cond)
    if m:
        rest = cond[m.end():].strip()
        n = _count(m.group("n"))
        if goal is None:
            goal = _strip_lead_sep(rest)
        elif rest.strip(" .!"):
            return None
        return ("sound", "clap", n, goal) if goal else None
    q = _quoted(cond)
    if q:  # „Fokus“ sage, …
        phrase, after = q
        m = re.match(r"^(?:sage|sag|tippe|schreibe)\b(.*)$", after, re.I | re.S)
        if m:
            rest = m.group(1)
            if goal is None:
                goal = _strip_lead_sep(rest)
            return ("phrase", phrase.strip(), 0, goal) if goal and phrase.strip() else None
    m = _PHRASE_DE_START.match(cond)
    if m:  # sage „Fokus“, …
        rest = m.group("rest").strip()
        q = _quoted(rest)
        if q:
            phrase, after = q
            goal = goal if goal is not None else _strip_lead_sep(after)
        elif goal is not None:
            phrase = rest
        else:
            parts = _split_sep(rest)
            if not parts:
                return None
            phrase, goal = parts
        phrase = phrase.strip(" .,!\"'“”„")
        return ("phrase", phrase, 0, goal) if phrase and goal and len(phrase.split()) <= 6 else None
    m = _PHRASE_DE_END.match(cond)
    if m:  # Fokus sage, …
        phrase = m.group("p").strip(" .,!\"'“”„")
        goal = goal if goal is not None else _strip_lead_sep(m.group("rest"))
        return ("phrase", phrase, 0, goal) if phrase and goal and len(phrase.split()) <= 6 else None
    m = _APP_DE.match(cond)
    if m:
        app = _app_name(m.group("app"), apps)
        goal = goal if goal is not None else _strip_lead_sep(m.group("rest"))
        return ("app", app, 0, goal) if app and goal else None
    return None


def _strip_lead_sep(rest: str) -> str:
    return _clean_goal(re.sub(r"^\s*(?:[,;:]|-\s)?\s*(?:then\s+|dann\s+)?", "", rest or "", flags=re.I))


def parse(text: str, apps: list[str] | None = None) -> Rule | None:
    """A new rule from one sentence, or None when the sentence is not a rule."""
    s = " ".join(str(text or "").split()).strip()
    if not s or s.endswith("?") or len(s) > 300:
        return None
    s = s.rstrip(".! ")
    got = None
    m = _ON_SOUND.match(s)  # "on a double clap, open Notes"
    if m:
        got = _cond_en(m.group("cond").strip(), None, apps)
        got = got if got and got[0] == "sound" else None
    for lead, tail, cond_fn in ((_LEAD_EN, _TAIL_EN, _cond_en), (_LEAD_DE, _TAIL_DE, _cond_de)):
        if got:
            break
        m = lead.match(s)
        if m:
            got = cond_fn(m.group("cond").strip(), None, apps)
        if got is None:
            m = tail.match(s)
            if m and not lead.match(s):
                got = cond_fn(m.group("cond").strip().rstrip(".!"), _clean_goal(m.group("goal")), apps)
        if got:
            break
    if not got:
        return None
    kind, value, count, goal = got
    goal = _clean_goal(goal)
    if not goal or goal.endswith("?") or len(goal) > 240 or _key(goal) == _key(value):
        return None
    if re.match(r"^(?:what|how|why|who|where|which|was|wie|warum|wer|wo|welche)\b", goal, re.I):
        return None  # "when I open Slack, what happens?" is a question, not a rule
    return Rule(id="", kind=kind, value=value, goal=goal, count=count, said=s)




# ---------------------------------------------------------------- how a rule is said back

def trigger_words(r: Rule) -> str:
    from spacedive.lang import t

    if r.kind == "phrase":
        return t("wenn du „{p}“ sagst", 'when you say "{p}"', p=r.value)
    if r.kind == "app":
        return t("wenn du {app} öffnest", "when you open {app}", app=r.value)
    if r.count == 2:
        return t("wenn du zweimal klatschst", "when you clap twice")
    if r.count == 1:
        return t("wenn du einmal klatschst", "when you clap once")
    return t("wenn du klatschst", "when you clap")


def describe(r: Rule) -> str:
    return f"{trigger_words(r)}: {r.goal}"


_RISKY = re.compile(r"\b(?:send|submit|delete|remove|erase|trash|buy|pay|order|purchase|checkout|post|publish|tweet|"
                    r"transfer|wire|merge|deploy|sende|schicke|lösche|loesche|entferne|kaufe|bezahle|bestelle|poste|"
                    r"veröffentliche|überweise)\b", re.I)


# ---------------------------------------------------------------- managing by voice

YES = frozenset(("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "save", "save it", "yes please", "yes save it",
                 "do it", "correct", "right", "confirm", "go ahead", "ja", "ja bitte", "jawohl", "genau", "speichern",
                 "speicher", "speichere", "speichere sie", "passt", "ok speichern", "mach", "mach das", "oui", "sì", "si",
                 "sí", "sim", "d'accord", "vale"))
NO = frozenset(("no", "nope", "cancel", "don't", "dont", "do not", "never mind", "nevermind", "forget it", "no thanks",
                "don't save", "dont save", "nein", "abbrechen", "lass es", "nicht speichern", "nein danke", "non", "não",
                "nao", "annulla", "cancelar"))

_LIST = re.compile(
    r"^(?:(?:what|which)\s+rules\s+(?:do\s+i\s+have|are\s+there|have\s+i\s+(?:got|set|made)|are\s+on)|"
    r"(?:list|show|read|tell)(?:\s+me)?\s+(?:all\s+)?(?:my\s+|the\s+)?rules|my\s+rules|"
    r"welche\s+regeln\s+(?:habe|hab|gibt\s+es|sind\s+an)(?:\s+ich)?|"
    r"(?:zeig|zeige|nenn|nenne|lies)(?:\s+mir)?\s+(?:alle\s+)?(?:meine|die)\s+regeln(?:\s+vor)?|meine\s+regeln)$", re.I)
_DELETE_ALL = re.compile(r"^(?:(?:delete|remove|forget|clear)\s+all\s+(?:my\s+|the\s+|of\s+my\s+)?rules|"
                         r"(?:lösche|lösch|loesche|entferne|vergiss)\s+alle\s+(?:meine\s+)?regeln)$", re.I)
_DELETE = re.compile(
    r"^(?:(?:delete|remove|forget|drop|cancel)\s+(?:the\s+|my\s+)?(?:rule\s+(?:number\s+)?(?P<n>\d+|one|two|three|four|"
    r"five|six|seven|eight|nine|ten)|rule\s+(?:for|about|with|when)\s+(?P<a>.+)|(?P<b>.+?)\s+rule)|"
    r"(?:lösche|lösch|loesche|entferne|vergiss)\s+(?:die\s+)?(?:regel\s+(?:nummer\s+)?(?P<dn>\d+|eins|zwei|drei|vier|"
    r"fünf|sechs|sieben|acht|neun|zehn)|regel\s+(?:für|mit|zu|wenn|bei)\s+(?P<da>.+)|(?P<db>.+?)[-\s]regel))$", re.I)
_PAUSE_ALL = re.compile(r"^(?:(?:pause|stop|disable|turn\s+off|switch\s+off|mute|hold)\s+(?:all\s+)?(?:my\s+|the\s+)?rules"
                        r"(?:\s+for\s+now)?|turn\s+(?:my\s+|the\s+)?rules\s+off|"
                        r"(?:pausiere|pausier|stoppe|stopp|deaktiviere)\s+(?:alle\s+)?(?:meine\s+|die\s+)?regeln|"
                        r"regeln\s+(?:pausieren|aus|ausschalten|stoppen|anhalten)|"
                        r"(?:schalte|schalt)\s+(?:die\s+|alle\s+|meine\s+)?regeln\s+aus)$", re.I)
_RESUME_ALL = re.compile(r"^(?:(?:resume|unpause|enable|turn\s+on|switch\s+on|restart|start)\s+(?:all\s+)?(?:my\s+|the\s+)?"
                         r"rules(?:\s+again)?|turn\s+(?:my\s+|the\s+)?rules\s+(?:back\s+)?on|"
                         r"(?:aktiviere|starte)\s+(?:alle\s+)?(?:meine\s+|die\s+)?regeln(?:\s+wieder)?|"
                         r"regeln\s+(?:wieder\s+)?(?:an|ein|fortsetzen|aktivieren)|"
                         r"(?:schalte|schalt)\s+(?:die\s+|alle\s+|meine\s+)?regeln\s+(?:wieder\s+)?(?:an|ein))$", re.I)
_PAUSE_ONE = re.compile(r"^(?:(?:pause|disable|turn\s+off|mute)\s+(?:the\s+|my\s+)?(?:rule\s+(?:number\s+)?(?P<n>\d+)|"
                        r"(?P<b>.+?)\s+rule)|(?:pausiere|deaktiviere)\s+(?:die\s+)?(?:regel\s+(?:nummer\s+)?(?P<dn>\d+)|"
                        r"(?P<db>.+?)[-\s]regel))$", re.I)
_RESUME_ONE = re.compile(r"^(?:(?:resume|enable|turn\s+on|unpause|unmute)\s+(?:the\s+|my\s+)?(?:rule\s+(?:number\s+)?"
                         r"(?P<n>\d+)|(?P<b>.+?)\s+rule)|(?:aktiviere)\s+(?:die\s+)?(?:regel\s+(?:nummer\s+)?(?P<dn>\d+)|"
                         r"(?P<db>.+?)[-\s]regel)(?:\s+wieder)?)$", re.I)
_CLAPS_ON = re.compile(r"^(?:(?:start\s+|keep\s+)?listen(?:ing)?\s+(?:out\s+)?(?:for|to)\s+(?:my\s+)?(?:claps?|clapping|hand\s*claps?)"
                       r"(?:\s+again)?|turn\s+on\s+(?:the\s+)?clap(?:s|ping)?(?:\s+(?:detection|listening))?|"
                       r"(?:hör|höre|hoer|achte)\s+auf\s+(?:mein\s+|das\s+)?klatschen|"
                       r"klatschen\s+(?:erkennen|an|einschalten)|klatsch[-\s]?erkennung\s+(?:an|ein))$", re.I)
_CLAPS_OFF = re.compile(r"^(?:(?:stop|quit)\s+listening\s+(?:out\s+)?(?:for|to)\s+(?:my\s+)?(?:claps?|clapping|hand\s*claps?)|"
                        r"(?:don'?t|do\s+not)\s+listen\s+(?:for|to)\s+(?:my\s+)?claps?(?:\s+anymore)?|"
                        r"turn\s+off\s+(?:the\s+)?clap(?:s|ping)?(?:\s+(?:detection|listening))?|"
                        r"(?:hör|höre|hoer)\s+auf\s*,?\s+auf\s+(?:mein\s+|das\s+)?klatschen\s+zu\s+(?:hören|hoeren|achten)|"
                        r"(?:hör|höre|hoer)\s+nicht\s+mehr\s+auf\s+(?:mein\s+|das\s+)?klatschen|"
                        r"klatschen\s+(?:aus|ausschalten|ignorieren)|klatsch[-\s]?erkennung\s+aus)$", re.I)

_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "eins": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8,
            "neun": 9, "zehn": 10}


def _plain(text: str) -> str:
    s = " ".join(str(text or "").split()).strip().rstrip(".!?")
    return re.sub(r"^(?:please|bitte|hey\s+spacedive|spacedive|okay|ok)\s*,?\s+", "", s, flags=re.I).strip()


def _num(word: str | None) -> int | None:
    if not word:
        return None
    return int(word) if word.isdigit() else _NUMBERS.get(word.lower())


def find(st: State, query: str | int) -> list[Rule]:
    """Rules named by their number in the list (1, 2 …), or by words in the trigger or the goal."""
    if isinstance(query, int):
        return [st.rules[query - 1]] if 1 <= query <= len(st.rules) else []
    if str(query).strip().isdigit():
        return find(st, int(str(query).strip()))
    q = _key(re.sub(r"^(?:the|my|die|meine)\s+", "", str(query), flags=re.I))
    q = re.sub(r"\b(?:clap|claps|clapping|klatsch|klatschen)\b", "clap", q)
    if not q:
        return []
    exact = [r for r in st.rules if _key(r.value) == q]
    if exact:
        return exact
    return [r for r in st.rules if q in _key(r.value) or q in _key(r.goal)]


@dataclass
class Heard:
    """What a sentence was to the rules: a line to say (`say`), or a rule that fired (`goal` to run instead)."""
    say: str = ""
    goal: str = ""
    rule: Rule | None = None


# Goals that a rule just handed to the task path: they are never matched against phrase rules again.
_FROM_RULE: deque[tuple[str, float]] = deque(maxlen=16)


def mark_from_rule(goal: str) -> None:
    _FROM_RULE.append((_key(goal), time.monotonic()))


def from_rule(text: str, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    k = _key(text)
    return any(k == g and now - t < 30.0 for g, t in _FROM_RULE)


def _apps() -> list[str]:
    try:
        from spacedive.act import actions

        return actions.installed_apps()
    except Exception:  # noqa: BLE001
        return []


def hear(utterance: str, *, apps: list[str] | None = None, now: float | None = None,
         engine: "Engine | None" = None) -> Heard | None:
    """A sentence said or typed to Spacedive, before anything else looks at it. None: not about rules."""
    from spacedive.lang import t

    text = _plain(utterance)
    if not text or from_rule(utterance):
        return None
    now = time.time() if now is None else now
    engine = engine if engine is not None else _ENGINE[0]
    low = text.casefold()

    # an answer to "Save it? Say yes." (rules.json is only written when something waits)
    if load().pending:
        with changing() as st:
            pend = st.pending
            if pend and now - float(pend.get("at", 0)) > PENDING_S:
                pend = None
            st.pending = None  # answered, too old, or something else was said: the question is over
            if pend:
                yes = low in YES or bool(re.match(r"^(?:yes|ja|ok|okay|sure|oui|sì|sí)\b[ ,]", low))
                no = low in NO or bool(re.match(r"^(?:no|nein|non|cancel|abbrechen)\b[ ,]", low))
                if no:
                    return Heard(say=t("Nicht gespeichert.", "Not saved."))
                if yes:
                    return Heard(say=_apply_pending(st, pend, engine))

    if _LIST.match(text):
        return Heard(say=spoken_list(load()))
    if _CLAPS_ON.match(text):
        return Heard(say=_claps(True, engine))
    if _CLAPS_OFF.match(text):
        return Heard(say=_claps(False, engine))
    if _PAUSE_ALL.match(text):
        with changing() as st:
            st.paused = True
        _refresh(engine)
        return Heard(say=t("Regeln pausiert. Sag „Regeln wieder an“, um sie fortzusetzen.",
                           'Rules paused. Say "resume rules" to turn them back on.'))
    if _RESUME_ALL.match(text):
        with changing() as st:
            st.paused = False
        _refresh(engine)
        return Heard(say=t("Regeln laufen wieder.", "Rules are back on."))
    if _DELETE_ALL.match(text):
        st = load()
        if not st.rules:
            return Heard(say=t("Du hast keine Regeln.", "You have no rules."))
        with changing() as st:
            st.pending = {"do": "delete_all", "at": now}
        return Heard(say=t("Alle {n} Regeln löschen? Sag ja.", "Delete all {n} rules? Say yes.", n=len(st.rules)))
    for rx, verb in ((_DELETE, "delete"), (_PAUSE_ONE, "pause"), (_RESUME_ONE, "resume")):
        m = rx.match(text)
        if m:
            g = m.groupdict()
            n = _num(g.get("n") or g.get("dn"))
            q = n if n is not None else (g.get("a") or g.get("b") or g.get("da") or g.get("db") or "")
            said = _change_one(verb, q, engine)
            if said:
                return Heard(say=said)
    looks = any(rx.match(text) for rx in (_LEAD_EN, _TAIL_EN, _LEAD_DE, _TAIL_DE, _ON_SOUND))
    rule = parse(text, apps if apps is not None else _apps()) if looks else None
    if rule is not None:
        st = load()
        old = [r for r in st.rules if r.same_trigger(rule)]
        line = t("Neue Regel: {rule}.", "New rule: {rule}.", rule=describe(rule))
        if old:
            line += t(" Sie ersetzt: {old}.", " It replaces: {old}.", old=old[-1].goal)
        if _RISKY.search(rule.goal):
            line += t(" Vor dem Senden, Löschen oder Bezahlen frage ich trotzdem.",
                      " I'll still ask before anything is sent, deleted or paid.")
        line += t(" Speichern? Sag ja.", " Save it? Say yes.")
        with changing() as st:
            st.pending = {"do": "add", "at": now, "rule": asdict(rule)}
        return Heard(say=line)
    # a phrase rule: the words are the trigger
    st = load()
    if st.rules and not st.paused:
        key = _key(text)
        hit = [r for r in st.rules if r.enabled and r.kind == "phrase" and _key(r.value) == key]
        if hit:
            rule = max(hit, key=lambda r: (r.specificity, r.revision))
            eng = engine or Engine(run=None)
            why = eng.allow(rule, event=f"phrase:{key}:{time.monotonic():.1f}")
            if why:
                print(f"  · rule {rule.id} held ({why})", flush=True)
                return Heard(say="") if why == "cooldown" else None
            mark_from_rule(rule.goal)
            return Heard(goal=rule.goal, rule=rule)
    return None


def _apply_pending(st: State, pend: dict[str, Any], engine: "Engine | None") -> str:
    from spacedive.lang import t

    what = pend.get("do")
    if what == "delete_all":
        n = len(st.rules)
        st.rules = []
        _refresh(engine, after=st)
        return t("Alle {n} Regeln gelöscht.", "All {n} rules deleted.", n=n)
    if what == "add":
        data = dict(pend.get("rule") or {})
        try:
            rule = Rule(**{k: v for k, v in data.items() if k in Rule.__dataclass_fields__})
        except TypeError:
            return t("Nicht gespeichert.", "Not saved.")
        st.rules = [r for r in st.rules if not r.same_trigger(rule)]  # the newer rule for the same trigger wins
        rule.id = st.next_id()
        rule.revision = st.next_revision()
        rule.created = time.time()
        rule.enabled = True
        st.rules.append(rule)
        if rule.kind == "sound" and st.claps == "off":
            st.claps = "auto"  # a new clap rule turns listening back on
        line = t("Gespeichert: {rule}.", "Saved: {rule}.", rule=describe(rule))
        if st.paused:
            line += t(" Regeln sind gerade pausiert.", " Rules are paused right now.")
        _refresh(engine, after=st)
        if rule.kind == "sound":
            line += " " + _listen_line(engine, st)
        return line.strip()
    return t("Nicht gespeichert.", "Not saved.")


def _change_one(verb: str, query: str | int, engine: "Engine | None") -> str:
    from spacedive.lang import t

    st = load()
    hits = find(st, query)
    if not hits:
        if not st.rules:
            return t("Du hast keine Regeln.", "You have no rules.")
        return t("Ich finde keine Regel zu „{q}“.", 'I can\'t find a rule for "{q}".', q=str(query))
    if len(hits) > 1:
        listed = "; ".join(f"{st.rules.index(r) + 1}, {describe(r)}" for r in hits)
        return t("Mehrere Regeln passen: {list}. Sag die Nummer, zum Beispiel: lösche Regel 2.",
                 "Several rules match: {list}. Say the number, for example: delete rule 2.", list=listed)
    target = hits[0]
    with changing() as st:
        for r in list(st.rules):
            if r.id == target.id:
                if verb == "delete":
                    st.rules.remove(r)
                else:
                    r.enabled = verb == "resume"
                    r.revision = st.next_revision()
    _refresh(engine)
    if verb == "delete":
        return t("Gelöscht: {rule}.", "Deleted: {rule}.", rule=describe(target))
    if verb == "pause":
        return t("Pausiert: {rule}.", "Paused: {rule}.", rule=describe(target))
    return t("Läuft wieder: {rule}.", "Back on: {rule}.", rule=describe(target))


def spoken_list(st: State) -> str:
    from spacedive.lang import t

    rows = [f"{i}, {describe(r)}" + ("" if r.enabled else t(" (pausiert)", " (paused)")) for i, r in enumerate(st.rules, 1)]
    if not rows:
        return t("Du hast noch keine Regeln. Sag zum Beispiel: Immer wenn ich Slack öffne, schalte die Mitteilungen stumm.",
                 "You have no rules yet. Say for example: whenever I open Slack, mute notifications.")
    head = t("Alle Regeln sind pausiert. ", "All rules are paused. ") if st.paused else ""
    if len(rows) == 1:
        return head + t("Eine Regel: {list}.", "One rule: {list}.", list=rows[0])
    return head + t("{n} Regeln: {list}.", "{n} rules: {list}.", n=len(rows), list="; ".join(rows))


# ---------------------------------------------------------------- claps

def claps_wanted(st: State) -> bool:
    if st.claps == "off" or st.paused:
        return False
    return st.claps == "on" or any(r.enabled and r.kind == "sound" for r in st.rules)


def _no_mic_line() -> str:
    from spacedive.lang import t

    return t("Das Mikrofon ist für Spacedive nicht freigegeben, darum kann ich nicht auf Klatschen hören. "
             "spacedive doctor zeigt, wie du es einschaltest.",
             "Microphone access is off for Spacedive, so I can't listen for claps. Run spacedive doctor to see how "
             "to turn it on.")


def _listen_line(engine: "Engine | None", st: State) -> str:
    from spacedive.lang import t

    if engine is None or not claps_wanted(st):
        return ""
    if engine.listen_error == "no_permission":
        return _no_mic_line()
    if engine.listening:
        return t("Ich höre jetzt auf Klatschen.", "I'm listening for claps now.")
    return ""


def _claps(on: bool, engine: "Engine | None") -> str:
    from spacedive.lang import t

    with changing() as st:
        st.claps = "on" if on else "off"
    _refresh(engine, after=st)
    if not on:
        return t("Ich höre nicht mehr auf Klatschen.", "Stopped listening for claps.")
    if engine is not None and engine.listen_error == "no_permission":
        return _no_mic_line()
    line = t("Ich höre auf Klatschen. Sag „hör auf, auf Klatschen zu hören“, um es auszuschalten.",
             'Listening for claps. Say "stop listening for claps" to turn it off.')
    if st.paused:
        line = t("Regeln sind pausiert: Ich höre erst auf Klatschen, wenn sie wieder laufen.",
                 "Rules are paused: I'll listen for claps once they're back on.")
    elif not any(r.enabled and r.kind == "sound" for r in st.rules):
        line += t(" Noch gibt es keine Klatsch-Regel. Sag zum Beispiel: wenn ich zweimal klatsche, öffne Notizen.",
                  " There's no clap rule yet. Say for example: when I clap twice, open Notes.")
    return line


def _refresh(engine: "Engine | None", after: State | None = None) -> None:
    if engine is not None:
        try:
            engine.sync(after)
        except Exception as e:  # noqa: BLE001
            print(f"  ! rules: {e}", flush=True)


# ---------------------------------------------------------------- firing

class Engine:
    """Turns events into goals, with the guards. `run(goal, rule)` hands a goal to the normal task path; `busy()` is
    True while a task runs. In the app, `start()` also watches the front app and, when wanted, listens for claps."""

    def __init__(self, run: Callable[[str, Rule], Any] | None, *, busy: Callable[[], bool] | None = None,
                 quiet: Callable[[], str] | None = None, clock: Callable[[], float] = time.monotonic,
                 front: Callable[[], str] | None = None, listener: Any = None,
                 on_change: Callable[[], Any] | None = None) -> None:
        self.run = run
        self.busy = busy or (lambda: False)
        self.quiet = quiet or (lambda: "")   # why claps are not heard right now (speaking, talk key held …)
        self.clock = clock
        self.front = front
        self.listener = listener
        self.on_change = on_change
        self.state = State()
        self._mtime = -1.0
        self._last: dict[str, float] = {}     # rule id → when it last fired
        self._fired: deque[float] = deque(maxlen=64)
        self._seen: deque[str] = deque(maxlen=256)  # event ids already used
        self._hold_until = -1e9
        self._busy_seen = -1e9
        self._prev_front: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.listen_error = ""
        self.listening = False
        self.notes: list[str] = []          # what happened, for the log and tests

    # -- the rules on disk

    def reload(self, force: bool = False) -> State:
        try:
            m = path().stat().st_mtime
        except OSError:
            m = 0.0
        if force or m != self._mtime:
            self._mtime = m
            self.state = load()
        return self.state

    def sync(self, after: State | None = None) -> None:
        """The rules changed (`after`: the new state, before it reaches the file): start or stop listening for claps to
        match."""
        if after is not None:
            self.state = after
            self._mtime = -1.0  # the file is read again on the next tick, once it is written
        else:
            self.reload(force=True)
        self._claps_sync()
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001  (the panel line is extra)
                pass

    # -- guards

    def allow(self, rule: Rule, event: str = "") -> str:
        """"" when `rule` may fire now, else why not (and the firing is counted when it may)."""
        now = self.clock()
        if event and event in self._seen:
            return "same event"
        if now < self._hold_until:
            return "held"
        try:
            from spacedive import safety

            if safety.paused():
                return "paused"
        except Exception:  # noqa: BLE001
            pass
        last = self._last.get(rule.id)
        if last is not None and now - last < COOLDOWN_S.get(rule.kind, 2.0):
            return "cooldown"
        recent = [t for t in self._fired if now - t < 60.0]
        if len(recent) >= MAX_PER_MINUTE:
            self._hold_until = now + HOLD_S
            self._note("held: too many firings in a minute")
            try:
                from spacedive.lang import t
                from spacedive.pointer import buddy

                buddy.notice(t("Regeln haben zu oft ausgelöst. Ich halte sie eine Minute an.",
                               "Rules fired too often, so I'm holding them for a minute."))
            except Exception:  # noqa: BLE001
                pass
            return "held"
        if event:
            self._seen.append(event)
        self._last[rule.id] = now
        self._fired.append(now)
        return ""

    def _settling(self) -> str:
        now = self.clock()
        if self.busy():
            self._busy_seen = now
            return "a task runs"
        if now - self._busy_seen < SETTLE_S:
            return "a task just ended"
        return ""

    def pick(self, kind: str, value: str = "", count: int = 0) -> Rule | None:
        st = self.reload()
        if st.paused:
            return None
        hits = []
        for r in st.rules:
            if not r.enabled or r.kind != kind:
                continue
            if kind == "sound":
                if r.count not in (0, count):
                    continue
            elif _key(r.value) != _key(value):
                continue
            hits.append(r)
        return max(hits, key=lambda r: (r.specificity, r.revision)) if hits else None

    def _note(self, line: str) -> None:
        self.notes.append(line)
        print(f"  · rules: {line}", flush=True)

    def _fire(self, rule: Rule, event: str) -> bool:
        why = self._settling() or self.allow(rule, event)
        if why:
            self._note(f"rule {rule.id} not fired ({why})")
            return False
        self._busy_seen = self.clock()  # its own task: what happens next is settling, not a new event
        self._note(f"rule {rule.id} fired: {describe(rule)}")
        mark_from_rule(rule.goal)
        if self.run is not None:
            threading.Thread(target=self.run, args=(rule.goal, rule), daemon=True, name="rule-run").start()
        return True

    # -- events

    def on_app(self, name: str) -> bool:
        """`name` came to the front (opened or switched to)."""
        rule = self.pick("app", name)
        return self._fire(rule, f"app:{_key(name)}:{self.clock():.1f}") if rule else False

    def on_clap(self, ev: Any) -> bool:
        rule = self.pick("sound", "clap", int(getattr(ev, "count", 1)))
        if rule is None:
            return False
        return self._fire(rule, f"clap:{getattr(ev, 'id', '')}")

    def watch_front(self) -> None:
        """One look at the front app: a change to an app with a rule fires it."""
        if self.front is None:
            return
        try:
            name = self.front() or ""
        except Exception:  # noqa: BLE001
            return
        prev, self._prev_front = self._prev_front, name
        if prev is None or not name or name == prev or name in ("Spacedive", "spacedive-buddy", "loginwindow"):
            return
        self.on_app(name)

    # -- the app's loop

    def _claps_sync(self) -> None:
        if self.listener is None:
            return
        want = claps_wanted(self.state)
        if want and not self.listener.on:
            err = self.listener.start()
            self.listen_error = err
            self.listening = not err
            if err:
                self._note(f"claps not heard: {err}")
            else:
                self._note("listening for claps")
        elif not want and self.listener.on:
            self.listener.stop()
            self.listening = False
            self.listen_error = ""
            self._note("stopped listening for claps")
        else:
            self.listening = bool(self.listener.on)

    def tick(self) -> None:
        seen = self._mtime
        st = self.reload()
        if self._mtime != seen:  # changed elsewhere (the terminal, another sentence): listen or not to match
            self._claps_sync()
            if self.on_change is not None:
                try:
                    self.on_change()
                except Exception:  # noqa: BLE001
                    pass
        self._settling()  # remembers a task seen running, so the settle time counts from its end
        if not st.paused and any(r.enabled and r.kind == "app" for r in st.rules):
            self.watch_front()
        else:
            self._prev_front = None  # no app rule: nothing to compare with when one is added

    def start(self) -> "Engine":
        _ENGINE[0] = self
        self.reload(force=True)
        self._claps_sync()

        def loop() -> None:
            while not self._stop.wait(POLL_S):
                try:
                    self.tick()
                except Exception as e:  # noqa: BLE001
                    print(f"  ! rules: {e}", flush=True)

        self._thread = threading.Thread(target=loop, daemon=True, name="rules-watch")
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self.listener is not None and self.listener.on:
            self.listener.stop()
        if _ENGINE[0] is self:
            _ENGINE[0] = None


_ENGINE: list[Engine | None] = [None]


def listening_for_claps() -> bool:
    """For the menu-bar state: the microphone is open for claps now."""
    e = _ENGINE[0]
    return bool(e is not None and e.listening)


def start_in_app(run: Callable[[str, Rule], Any], *, busy: Callable[[], bool], quiet: Callable[[], str],
                 front: Callable[[], str] | None = None) -> Engine:
    """The running app: watch the front app, listen for claps when wanted, fire rules through `run`."""
    from spacedive.voice import claps

    engine: Engine

    def heard(ev: claps.ClapEvent) -> None:
        print(f"  👏 {'double clap' if ev.count == 2 else 'clap'} (#{ev.id})", flush=True)
        engine.on_clap(ev)

    def panel() -> None:
        try:
            from spacedive.pointer import buddy

            b = buddy._BUDDY
            if b is not None and b.proc is not None and b.proc.poll() is None:
                b.panel_state()
        except Exception:  # noqa: BLE001
            pass

    if front is None:
        from spacedive.act import actions

        front = actions.frontmost_app
    engine = Engine(run, busy=busy, quiet=quiet, front=front, listener=claps.ClapListener(heard, quiet=quiet),
                    on_change=panel)
    return engine.start()


# ---------------------------------------------------------------- terminal

def main(argv: list[str]) -> int:
    """`spacedive rules [list | delete N|TEXT | pause [N|TEXT] | resume [N|TEXT] | claps on|off|auto] [--json]`."""
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    cmd = args[0] if args else "list"
    rest = " ".join(args[1:]).strip()
    if cmd in ("list", "ls"):
        st = load()
        if as_json:
            print(json.dumps({"paused": st.paused, "claps": st.claps, "rules": [asdict(r) for r in st.rules]},
                             ensure_ascii=False, indent=1))
            return 0
        if not st.rules:
            print('no rules yet (say "whenever I open Slack, mute notifications")')
            return 0
        if st.paused:
            print("all rules are paused (spacedive rules resume)")
        for i, r in enumerate(st.rules, 1):
            trig = {"phrase": f'say "{r.value}"', "app": f"open {r.value}",
                    "sound": {0: "clap", 1: "clap once", 2: "clap twice"}.get(r.count, "clap")}[r.kind]
            print(f"{i:>2}  {trig:<24}  {r.goal}{'' if r.enabled else '  (paused)'}")
        print(f"rules file: {path()}")
        return 0
    if cmd in ("delete", "rm", "remove"):
        if not rest:
            print("usage: spacedive rules delete N|TEXT|all")
            return 1
        with changing() as st:
            gone = list(st.rules) if rest == "all" else find(st, rest)
            if len(gone) > 1 and rest != "all":
                print("several rules match; use the number:")
                for r in gone:
                    print(f"  {st.rules.index(r) + 1}  {r.kind} {r.value}: {r.goal}")
                return 2
            st.rules = [r for r in st.rules if r not in gone]
        print(f"deleted {len(gone)}" if gone else "not found")
        return 0 if gone else 2
    if cmd in ("pause", "resume"):
        on = cmd == "resume"
        with changing() as st:
            if not rest:
                st.paused = not on
                print("rules paused" if not on else "rules on")
                return 0
            hits = find(st, rest)
            if len(hits) != 1:
                print("not found" if not hits else "several rules match; use the number")
                return 2
            hits[0].enabled = on
            hits[0].revision = st.next_revision()
        print(("back on: " if on else "paused: ") + hits[0].goal)
        return 0
    if cmd == "claps" and rest in ("on", "off", "auto"):
        with changing() as st:
            st.claps = rest
        print(f"claps: {rest}")
        return 0
    print(main.__doc__)
    return 1
