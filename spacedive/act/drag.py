"""Drag and drop: the gesture, the spoken phrases, and where to drop on the observed screen.

Three parts, all plain code (no model):

* **Gesture** ``perform(start, end, sink)``: mouse moved to the source → button down → hold (so Calendar,
  Finder and timelines register a press, not a click) → at least 12 eased (ease-in-out) dragged events with
  small delays → dwell over the target (drop targets highlight, spring-loaded folders wake) → button up.
  Every point is marked as Spacedive's own move first, so the takeover watch does not stop the task.
  ``QuartzSink`` posts real CGEvents; tests use ``RecordingSink``.
* **Phrases** ``parse(text)``: "drag X to Y", "move X to tomorrow / Friday / Dec 18 at 3pm", "put X first",
  "move X before Y", "zieh X nach Y", "verschieb X auf morgen", "leg X in Y", "kannst du X auf morgen verschieben".
* **Plan** ``plan(screen, request)``: the source and the drop point from the Accessibility tree: an element by
  label, a calendar day column by its header (drop at the column's x, the event's y = same time, other day),
  "first"/"before"/"after" in a row (timeline). What the AX tree lacks is left to the caller (vision fallback).
"""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)
from spacedive.act.synth import mouse_event  # explicit modifier flags, one shared source

import datetime as dt
import math
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Protocol

MIN_STEPS = 12
STEPS = max(MIN_STEPS, int(os.environ.get("AUTODO_DRAG_STEPS", "24")))
HOLD_S = float(os.environ.get("AUTODO_DRAG_HOLD_S", "0.25"))     # button down, still: the app sees a press
STEP_S = float(os.environ.get("AUTODO_DRAG_STEP_S", "0.012"))    # between dragged events (~24 steps ≈ 0.3 s)
DWELL_S = float(os.environ.get("AUTODO_DRAG_DWELL_S", "0.18"))   # over the target before the release


# ------------------------------------------------------------------ gesture


def ease_in_out(t: float) -> float:
    """Cosine ease: slow start, slow end, symmetric. 0 → 0, 1 → 1."""
    t = min(1.0, max(0.0, t))
    return 0.5 - math.cos(math.pi * t) / 2


def path(start: tuple[float, float], end: tuple[float, float], steps: int = STEPS) -> list[tuple[float, float]]:
    """The dragged positions after the press: `steps` (at least 12) eased points, the last one exactly `end`."""
    steps = max(MIN_STEPS, int(steps))
    (x0, y0), (x1, y1) = start, end
    out = []
    for i in range(1, steps + 1):
        f = ease_in_out(i / steps)
        out.append((x0 + (x1 - x0) * f, y0 + (y1 - y0) * f))
    out[-1] = (float(x1), float(y1))
    return out


class Sink(Protocol):
    def post(self, kind: str, x: float, y: float) -> None: ...


class RecordingSink:
    """Test sink: records (kind, x, y) and nothing reaches the screen."""

    def __init__(self) -> None:
        self.events: list[tuple[str, float, float]] = []

    def post(self, kind: str, x: float, y: float, always: bool = False) -> None:
        self.events.append((kind, round(x, 2), round(y, 2)))


class QuartzSink:
    """Real HID mouse events (left button). kind: move | down | drag | up."""

    def post(self, kind: str, x: float, y: float, always: bool = False) -> None:
        """`always`: cleanup after a stop (carry the item back, let go) goes out even though a stop was asked for."""
        import Quartz  # type: ignore

        types = {"move": Quartz.kCGEventMouseMoved, "down": Quartz.kCGEventLeftMouseDown,
                 "drag": Quartz.kCGEventLeftMouseDragged, "up": Quartz.kCGEventLeftMouseUp}
        ev = mouse_event(types[kind], (x, y), Quartz.kCGMouseButtonLeft, Q=Quartz)  # no held modifier rides along
        if kind != "move":
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, 1)
        synth_post(ev, Q=Quartz, always=always)


def _mark_own(x: float, y: float) -> None:
    try:
        from spacedive import control

        control.autodo_moved(x, y)
    except Exception:  # noqa: BLE001
        pass


def perform(start: tuple[float, float], end: tuple[float, float], *, sink: Sink | None = None, steps: int = STEPS,
            hold_s: float = HOLD_S, step_s: float = STEP_S, dwell_s: float = DWELL_S,
            sleep: Callable[[float], None] = time.sleep, mark: Callable[[float, float], None] = _mark_own) -> list[tuple[float, float]]:
    """Press at `start`, hold, glide (eased) to `end`, dwell, release. Returns the dragged points."""
    sink = sink or QuartzSink()
    pts = path(start, end, steps)

    def post(kind: str, x: float, y: float) -> None:
        mark(x, y)
        sink.post(kind, x, y)

    post("move", *start)
    sleep(0.05)
    post("down", *start)
    released = False
    last = start
    try:
        sleep(hold_s)
        for x, y in pts:
            post("drag", x, y)
            last = (x, y)
            sleep(step_s)
        sleep(dwell_s)
        post("drag", *end)  # one more event over the target: some drop targets accept only after a second hover event
        last = end
        sleep(0.03)
        post("up", *end)
        released = True
    finally:
        if not released:
            # Stopped (Esc, the talk key) or a failed post mid-gesture: carry the item back and let go where it was
            # picked up, so nothing is dropped half-way. These events go out even though a stop was asked for.
            _put_back(sink, last, start, mark)
    return pts


def _cleanup_post(sink: Sink, kind: str, x: float, y: float) -> None:
    import inspect

    try:
        takes_always = "always" in inspect.signature(sink.post).parameters
    except (TypeError, ValueError):
        takes_always = False
    if takes_always:
        sink.post(kind, x, y, always=True)  # type: ignore[call-arg]
    else:
        sink.post(kind, x, y)


def _put_back(sink: Sink, at: tuple[float, float], start: tuple[float, float],
              mark: Callable[[float, float], None]) -> None:
    """Glide back from `at` to `start` (a few dragged events), then release at `start`. Never raises."""
    try:
        if at != start:
            for x, y in path(at, start, MIN_STEPS)[:: max(1, MIN_STEPS // 4)] + [start]:
                mark(x, y)
                _cleanup_post(sink, "drag", x, y)
        mark(*start)
        _cleanup_post(sink, "up", *start)
    except Exception:  # noqa: BLE001
        try:  # whatever happened, the button must not stay down
            _cleanup_post(sink, "up", *at)
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ phrases

ARTICLES = r"(?:the|my|this|that|a|an|der|die|das|den|dem|des|mein|meine|meinen|meinem|ein|eine|einen)"
_LEAD_EN = r"^(?:hey\s+\w+[,\s]+)?(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|now\s+)*"
_LEAD_DE = r"^(?:hey\s+\w+[,\s]+)?(?:bitte\s+|kannst\s+du\s+|könntest\s+du\s+|jetzt\s+)*"
DRAG_VERBS_EN = r"drag|move|put|drop|reorder|place|shift|reschedule|push"
DRAG_VERBS_DE = r"zieh|ziehe|verschieb|verschiebe|schieb|schiebe|leg|lege|setz|setze|beweg|bewege|pack|packe"
_EXPLICIT = re.compile(r"\b(?:drag|drop|zieh|ziehe|ziehen|drag\s+and\s+drop)\b", re.I)
_TAIL = r"\s*(?:please|bitte|for\s+me|für\s+mich)?\s*[.!?]*\s*$"
_POSITIONS = {
    "first": r"first|to\s+the\s+(?:start|front|beginning)|at\s+the\s+(?:start|front|beginning)|an\s+den\s+anfang|nach\s+vorne?|ganz\s+nach\s+vorne?|zuerst|als\s+erstes?",
    "last": r"last|to\s+the\s+end|at\s+the\s+end|ans\s+ende|an\s+das\s+ende|nach\s+hinten|ganz\s+nach\s+hinten|als\s+letztes?",
}
_RX_POS = [re.compile(_LEAD_EN + rf"(?:{DRAG_VERBS_EN})\s+(?P<src>.+?)\s+(?P<pos>{_POSITIONS[p]}){_TAIL}", re.I) for p in _POSITIONS] + \
          [re.compile(_LEAD_DE + rf"(?:{DRAG_VERBS_DE})\s+(?P<src>.+?)\s+(?P<pos>{_POSITIONS[p]}){_TAIL}", re.I) for p in _POSITIONS]
_RX_EN = re.compile(_LEAD_EN + rf"(?P<verb>{DRAG_VERBS_EN})\s+(?P<src>.+?)\s+(?P<prep>over\s+to|on\s+to|onto|into|to|in|on|before|after|in\s+front\s+of|behind|by)\s+(?P<dst>.+?){_TAIL}", re.I)
_RX_DE = re.compile(_LEAD_DE + rf"(?P<verb>{DRAG_VERBS_DE})\s+(?P<src>.+?)\s+(?P<prep>nach|auf|in|ins|in\s+den|in\s+die|zu|zum|zur|vor|hinter|an|um)\s+(?P<dst>.+?){_TAIL}", re.I)
_RX_DE_END = re.compile(_LEAD_DE + rf"(?P<src>.+?)\s+(?P<prep>nach|auf|in|ins|zu|zum|zur|vor|hinter|an|um)\s+(?P<dst>.+?)\s+"
                        rf"(?P<verb>ziehen|verschieben|schieben|legen|setzen|bewegen|packen){_TAIL}", re.I)


@dataclass
class DragRequest:
    source: str                         # what to pick up, articles removed ("crit", "whale clip", "report.pdf")
    target: str = ""                    # where to drop, as said ("Archive", "tomorrow", "Friday at 3pm")
    prep: str = ""                      # to/into/before/after/nach/auf/vor/hinter … (normalised: to|before|after)
    position: str | None = None         # first | last (a row/timeline)
    when: "When | None" = None          # a date/time target ("tomorrow", "Friday", "by one day", "at 3pm")
    explicit: bool = False              # the user said drag/zieh/drop
    text: str = ""

    @property
    def is_date_move(self) -> bool:
        return self.when is not None


@dataclass
class When:
    date: dt.date | None = None         # an absolute day
    days: int | None = None             # relative to the event's own day ("one day later", "next week")
    time: tuple[int, int] | None = None  # hour, minute ("at 3pm", "um 15 Uhr")
    label: str = ""                     # what was said


def _strip_articles(s: str) -> str:
    s = re.sub(rf"^(?:{ARTICLES})\s+", "", s.strip(), flags=re.I)
    return s.strip(" \"'“”«»,.")


def _norm_prep(p: str) -> str:
    p = " ".join(p.lower().split())
    if p in ("before", "in front of", "vor"):
        return "before"
    if p in ("after", "behind", "hinter"):
        return "after"
    return "to"


def parse(text: str, today: dt.date | None = None) -> DragRequest | None:
    """A spoken drag / move command → DragRequest, else None. Only the first line of a goal is read."""
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    if not line:
        return None
    explicit = bool(_EXPLICIT.search(line))
    for rx in _RX_POS:
        m = rx.match(line)
        if m:
            low = m.group("pos").lower()
            pos = "first" if re.fullmatch(_POSITIONS["first"], low, re.I) else "last"
            return DragRequest(source=_strip_articles(m.group("src")), position=pos, explicit=explicit, text=line)
    m = _RX_EN.match(line) or _RX_DE.match(line) or _RX_DE_END.match(line)
    if not m:
        return None
    src, dst, prep = _strip_articles(m.group("src")), m.group("dst").strip(" .!?"), m.group("prep")
    if not src or not dst:
        return None
    # "move on to the next step", "move to the left": no object → not a drag
    if src.lower() in ("on", "it", "es", "this", "that", "das") and not explicit:
        return None
    when = parse_when(f"{prep} {dst}", today)
    if when is None and prep.lower() == "by":
        return None
    return DragRequest(source=src, target=_strip_articles(dst), prep=_norm_prep(prep), when=when, explicit=explicit, text=line)


def wanted(goal: str) -> bool:
    """Should the click loop offer DRAG for this goal? (drag/move/put … words, EN or DE)"""
    return bool(re.search(rf"\b(?:{DRAG_VERBS_EN}|{DRAG_VERBS_DE}|ziehen|verschieben|schieben|legen|drag\s+and\s+drop|"
                          r"rearrange|reorder|umsortieren|anordnen)\b", goal or "", re.I))


# ------------------------------------------------------------------ dates

WEEKDAYS_EN = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAYS_DE = ["montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"]
MONTHS_EN = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
MONTHS_DE = ["januar", "februar", "märz", "april", "mai", "juni", "juli", "august", "september", "oktober", "november", "dezember"]
_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "einen": 1, "ein": 1, "eine": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7}


_MO_ABBR = {"jan": 1, "feb": 2, "mar": 3, "mär": 3, "maerz": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
            "oct": 10, "okt": 10, "nov": 11, "dec": 12, "dez": 12}
_WD_ABBR = {"mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3, "fri": 4, "sat": 5, "sun": 6}


def _month(word: str) -> int | None:
    w = word.lower().rstrip(".")
    for names in (MONTHS_EN, MONTHS_DE):
        if w in names:
            return names.index(w) + 1
    return _MO_ABBR.get(w)


def _weekday(word: str) -> int | None:
    """Full names, or the fixed English abbreviations ("die" is an article and "mit" a preposition, not days)."""
    w = word.lower().rstrip(".")
    for names in (WEEKDAYS_EN, WEEKDAYS_DE):
        if w in names:
            return names.index(w)
    return _WD_ABBR.get(w)


def _time(s: str) -> tuple[int, int] | None:
    from spacedive import spoken_time

    low = spoken_time.normalize(s).lower()  # "ten thirty", "at 10 30", "halb elf": as digits (speech writes no colon)
    if re.search(r"\b(?:noon|mittag|mittags)\b", low):
        return (12, 0)
    m = re.search(r"\b(?:at|um|@)\s*(\d{1,2})(?:[:.h](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.|uhr)?\b", low)
    if not m:
        m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|uhr)\b", low)
    if not m:
        m = re.search(r"(?<![\d.:])(\d{1,2}):(\d{2})(?![\d:])\s*(am|pm)?", low)  # "half past ten" → 10:30, no "at"
    if not m:
        return None
    h, mi, suf = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(".", "")
    if suf == "pm" and h < 12:
        h += 12
    if suf == "am" and h == 12:
        h = 0
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    return (h, mi)


def _today() -> dt.date:
    return dt.date.today()


def parse_when(phrase: str, today: dt.date | None = None) -> When | None:
    """'to tomorrow', 'to Friday at 3pm', 'auf morgen', 'by one day', 'a week later', 'to Dec 18', 'auf den 18.12.'."""
    today = today or _today()
    s = " ".join((phrase or "").lower().replace(",", " ").split())
    s_wo = re.sub(r"^(?:to|on|onto|by|for|auf|nach|an|am|zu|zum|um|over\s+to)\s+(?:den\s+|the\s+)?", "", s)
    when = When(label=phrase.strip(), time=_time(s))
    # relative to the event's own day
    m = re.search(r"\b(?:by\s+|um\s+)?(a|an|one|two|three|four|five|six|seven|\d+|einen|ein|eine|zwei|drei|vier|fünf|sechs|sieben)\s+"
                  r"(day|days|tag|tage|week|weeks|woche|wochen)\b(?:\s+(later|earlier|back|forward|später|früher|nach\s+hinten|nach\s+vorne))?", s)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUMBERS[m.group(1)]
        unit = 7 if m.group(2).startswith(("week", "woche")) else 1
        sign = -1 if (m.group(3) or "") in ("earlier", "back", "früher", "nach vorne") else 1
        when.days = sign * n * unit
        return when
    if re.search(r"\b(?:next\s+week|nächste\s+woche|naechste\s+woche)\b", s) and not re.search("|".join(WEEKDAYS_EN + WEEKDAYS_DE), s):
        when.days = 7
        return when
    if re.search(r"\b(?:day\s+after\s+tomorrow|übermorgen|uebermorgen)\b", s):
        when.date = today + dt.timedelta(days=2)
    elif re.search(r"\b(?:tomorrow|morgen)\b", s):
        when.date = today + dt.timedelta(days=1)
    elif re.search(r"\b(?:today|heute)\b", s):
        when.date = today
    elif re.search(r"\b(?:yesterday|gestern)\b", s):
        when.date = today - dt.timedelta(days=1)
    if when.date is None:
        m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
        if m:
            when.date = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if when.date is None:
        m = re.search(r"(?<!um )(?<!at )\b(\d{1,2})\.(\d{1,2})\.?(\d{2,4})?(?!\d)", s)
        if m:
            year = int(m.group(3)) if m.group(3) else None
            when.date = _upcoming(today, int(m.group(2)), int(m.group(1)), year)
    if when.date is None:
        m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th|\.)?\s+(?:of\s+)?([a-zäöü]{3,})\b", s)
        month = _month(m.group(2)) if m else None
        if m and month:
            when.date = _upcoming(today, month, int(m.group(1)))
    if when.date is None:
        m = re.search(r"\b([a-zäöü]{3,})\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\s*(?:am|pm|uhr|:))", s)
        month = _month(m.group(1)) if m else None
        if m and month:
            when.date = _upcoming(today, month, int(m.group(2)))
    if when.date is None:
        for w in re.findall(r"[a-zäöü]+", s_wo):
            wd = _weekday(w)
            if wd is not None:
                ahead = (wd - today.weekday()) % 7 or 7  # the next one; today's weekday means a week from today
                when.date = today + dt.timedelta(days=ahead)
                break
    if when.date is None and when.days is None:
        rest = re.sub(r"\b(?:at|um|noon|mittags?)\b|@", " ", s_wo)
        rest = re.sub(r"\d{1,2}(?:[:.h]\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.|uhr)?", " ", rest).strip()
        if when.time is not None and not rest:
            return when  # time only: same day, new time
        return None
    return when


def _safe_date(y: int, m: int, d: int) -> dt.date | None:
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def _upcoming(today: dt.date, month: int, day: int, year: int | None = None) -> dt.date | None:
    if year is not None:
        return _safe_date(year + 2000 if year < 100 else year, month, day)
    d = _safe_date(today.year, month, day)
    if d is not None and d < today - dt.timedelta(days=60):
        d = _safe_date(today.year + 1, month, day)
    return d


def date_labels(d: dt.date) -> dict[str, list[str]]:
    """Words a calendar header for `d` may show, lowercase: weekday names/abbreviations, month names, the day number."""
    wd = d.weekday()
    return {"weekday": [WEEKDAYS_EN[wd], WEEKDAYS_EN[wd][:3], WEEKDAYS_DE[wd], WEEKDAYS_DE[wd][:2]],
            "month": [MONTHS_EN[d.month - 1], MONTHS_EN[d.month - 1][:3], MONTHS_DE[d.month - 1], MONTHS_DE[d.month - 1][:3]],
            "day": [str(d.day)], "iso": [d.isoformat(), f"{d.day}.{d.month}.", f"{d.day:02d}.{d.month:02d}."]}


def header_score(label: str, d: dt.date) -> int:
    """How well an AX label names day `d` (0 = not at all). Needs the day number plus a weekday or month, or an ISO date."""
    low = _fold(label)
    if not low or len(low) > 80:
        return 0
    words = set(re.findall(r"[a-zäöü]+|\d+", low))
    lab = date_labels(d)
    if any(x in low for x in lab["iso"]):
        return 3
    if str(d.day) not in words:
        return 0
    score = 0
    if any(w in words for w in lab["weekday"]):
        score += 1
    if any(w in words for w in lab["month"]):
        score += 1
    if score and (str(d.year) in words or len(words) <= 4):
        score += 1
    # Another weekday or month named → a different day.
    others_wd = {w for i, n in enumerate(WEEKDAYS_EN) if i != d.weekday() for w in (n, n[:3])} | \
                {w for i, n in enumerate(WEEKDAYS_DE) if i != d.weekday() for w in (n,)}
    if words & others_wd:
        return 0
    return score


# ------------------------------------------------------------------ plan on the observed screen


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFC", str(s or "")).lower()
    return " ".join(re.sub(r"[_\-–—/]+", " ", s).split())


def label_score(label: str, query: str) -> float:
    """0..1: how well an element label names what was said ("whale clip" ~ "Whale.mov", "crit" ~ "Crit, 10:00 to 11:00")."""
    lab, q = _fold(label), _fold(query)
    if not lab or not q:
        return 0.0
    if lab == q:
        return 1.0
    if re.search(rf"(?<!\w){re.escape(q)}(?!\w)", lab):
        return 0.9 - min(0.3, (len(lab) - len(q)) / 200)
    words = [w for w in re.findall(r"\w+", q) if w not in {"clip", "file", "folder", "event", "the", "datei", "ordner", "termin"}]
    lw = set(re.findall(r"\w+", lab))
    if words and all(any(x == w or x.startswith(w) for x in lw) for w in words):
        return 0.7
    if words and any(w in lw for w in words if len(w) >= 3):
        return 0.4 * sum(1 for w in words if w in lw) / len(words)
    return 0.0


def candidates(screen: dict[str, Any]) -> list[dict[str, Any]]:
    """Every observed element with geometry that can be picked up or dropped on: controls and drag-only nodes, one per node."""
    out: dict[Any, dict[str, Any]] = {}
    for a in [*screen.get("actions", []), *screen.get("drag_nodes", [])]:
        if a.get("node") is None or not a.get("rect") or a.get("kind") not in ("click", "fill", "drag"):
            continue
        if a["node"] in out and out[a["node"]].get("kind") != "fill":
            continue
        out[a["node"]] = {**a, "label": str(a.get("label") or "").removeprefix("Focus ")}
    return list(out.values())


def centre(rect: dict[str, float]) -> tuple[float, float]:
    return rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2


def drop_point(src: dict[str, float], dst: dict[str, float], mode: str = "centre") -> tuple[float, float]:
    """Where to release. column: the target column's x at the source's y (calendar: same time, other day).
    before/after: just inside the target's left/right edge, at the source's row when they share it."""
    sx, sy = centre(src)
    dx, dy = centre(dst)
    if mode == "column":
        return dx, sy
    same_row = abs(sy - dy) < max(src["h"], dst["h"]) / 2 + 1
    y = sy if same_row else dy
    inset = min(8.0, dst["w"] * 0.15)
    if mode == "before":
        return dst["x"] + inset, y
    if mode == "after":
        return dst["x"] + dst["w"] - inset, y
    return dx, dy


def best(items: list[dict[str, Any]], query: str, *, exclude: Any = None) -> dict[str, Any] | None:
    """The single clearly best label match (score ≥ 0.4, ahead of the runner-up), else None."""
    scored = sorted(((label_score(a["label"], query), a) for a in items if a.get("node") != exclude), key=lambda t: -t[0])
    if not scored or scored[0][0] < 0.4:
        return None
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - 1e-9:
        # Same score: prefer the smaller element (the event, not the whole day column that contains its text).
        tied = [a for s, a in scored if s >= scored[0][0] - 1e-9]
        tied.sort(key=lambda a: a["rect"]["w"] * a["rect"]["h"])
        if len(tied) > 1 and tied[0]["rect"]["w"] * tied[0]["rect"]["h"] == tied[1]["rect"]["w"] * tied[1]["rect"]["h"]:
            return None
        return tied[0]
    return scored[0][1]


def find_day_header(items: list[dict[str, Any]], d: dt.date, below: dict[str, float] | None = None) -> dict[str, Any] | None:
    """The header (or column) labelled with day `d`; with `below`, one above that source wins ties."""
    scored = [(header_score(a["label"], d), a) for a in items]
    scored = [(s, a) for s, a in scored if s > 0]
    if not scored:
        return None
    top = max(s for s, _ in scored)
    pool = [a for s, a in scored if s == top]
    if below is not None:
        above = [a for a in pool if a["rect"]["y"] <= below["y"]]
        pool = above or pool
    pool.sort(key=lambda a: a["rect"]["h"])
    return pool[0]


def _row(items: list[dict[str, Any]], src: dict[str, Any]) -> list[dict[str, Any]]:
    """The other items in the source's row (same height band, not much taller). Anything overlapping the source
    across is the source itself (its label, its wrapper, its on-device text box), not a neighbour."""
    r = src["rect"]
    sy = centre(r)[1]
    return [a for a in items if a["node"] != src["node"] and abs(centre(a["rect"])[1] - sy) < r["h"] / 2 + 1 and a["rect"]["h"] <= r["h"] * 2
            and not (a["rect"]["x"] < r["x"] + r["w"] and r["x"] < a["rect"]["x"] + a["rect"]["w"])]


def plan(screen: dict[str, Any], req: DragRequest, *, today: dt.date | None = None) -> dict[str, Any]:
    """Resolve a DragRequest on the observed screen.

    Returns {"source": item|None, "target": item|None, "mode": centre|column|before|after, "to": point|None,
    "need": None | "source" | "target" | "date column", "date": date|None}. `need` says what the AX tree did not show."""
    items = candidates(screen)
    out: dict[str, Any] = {"source": None, "target": None, "mode": "centre", "to": None, "need": None, "date": None}
    src = best(items, req.source)
    out["source"] = src
    if src is None:
        out["need"] = "source"
        return out
    if req.position:
        row = _row(items, src)
        if not row:
            out["need"] = "target"
            return out
        if req.position == "first":
            first = min(row, key=lambda a: a["rect"]["x"])
            if first["rect"]["x"] > src["rect"]["x"]:
                out["need"] = None
                out["target"], out["mode"] = src, "noop"
                return out
            out["target"], out["mode"] = first, "before"
        else:
            last = max(row, key=lambda a: a["rect"]["x"] + a["rect"]["w"])
            out["target"], out["mode"] = last, "after"
        return out
    if req.when is not None:
        d = req.when.date
        if d is None:  # relative ("one day later") or time only: the event's own day is not in the AX tree
            out["need"] = "date column"
            return out
        out["date"] = d
        header = find_day_header([a for a in items if a["node"] != src["node"]], d, below=src["rect"])
        if header is None:
            out["need"] = "date column"
            return out
        out["target"], out["mode"] = header, "column"
        return out
    dst = best(items, req.target, exclude=src["node"])
    if dst is None:
        out["need"] = "target"
        return out
    out["target"], out["mode"] = dst, req.prep if req.prep in ("before", "after") else "centre"
    return out


def satisfied(screen: dict[str, Any], req: DragRequest | None, *, today: dt.date | None = None) -> bool:
    """After a drag: does this screen show the request done? Only what code can check: "first"/"last" (the item now
    leads or ends its row) and a move to a named day (the item now sits in that day's column). Else False: the model decides."""
    if req is None:
        return False
    items = candidates(screen)
    src = best(items, req.source)
    if src is None:
        return False
    if req.position:
        row = _row(items, src)
        if not row:
            return False
        if req.position == "first":
            return min(a["rect"]["x"] for a in row) > src["rect"]["x"]
        return max(a["rect"]["x"] + a["rect"]["w"] for a in row) < src["rect"]["x"] + src["rect"]["w"]
    if req.when is not None and req.when.date is not None:
        header = find_day_header([a for a in items if a["node"] != src["node"]], req.when.date, below=src["rect"])
        if header is None:
            return False
        x = centre(src["rect"])[0]
        return header["rect"]["x"] <= x <= header["rect"]["x"] + header["rect"]["w"]
    return False


def describe(src_label: str, dst_label: str) -> str:
    return f"{src_label[:40]} → {dst_label[:40]}"
