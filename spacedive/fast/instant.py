"""Instant commands: a small English and German grammar matched before any model call (about 1 ms).

    scroll down|up [N | a bit | a lot]      runter/hoch scrollen, scroll nach unten 5, ein bisschen runterscrollen
    next tab | previous tab                 nächster Tab | vorheriger Tab                  ⌃⇥ / ⌃⇧⇥
    zoom in | zoom out                      reinzoomen | rauszoomen, vergrößern            ⌘= / ⌘-
    press cmd+t | press return              drück Befehl T | drücke Enter
    click | double click | right click      klick | Doppelklick | Rechtsklick              at the pointer
    type hello | type "a b"                 tippe hallo | schreib "…"
    open Safari | open my Downloads         öffne Safari | öffne den Downloads-Ordner | Safari öffnen
    again | a little more                   nochmal | noch ein bisschen                   the last scroll, within 15 s
    scroll down a page | page down          eine Seite runter | Seite hoch | halbe Seite runter   85 % of the window
    scroll down 3 pages | by half a page    zwei Seiten hoch
    another page | one more page            noch eine Seite                 the last scroll again within 15 s, else a page

A phrase that only looks like one of these ("open the report and send it to Lena", "type a note to Lena")
returns None and goes to the router as before. `open` matches only an installed app or a known folder, so
"open the invoice" still goes to the model. Every match runs through the approval broker (spacedive/broker, the
same gate as the desktop loop, audited) and the run mode (spacedive/act/run_mode.py): Dry run shows the buddy at
the pointer and posts nothing; Background opens apps without bringing them forward; Drive acts as a person.
"""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)

import math
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

REPEAT_WINDOW_S = 15.0
NOTCH_LINES = 3          # one wheel notch
DEFAULT_NOTCHES = 3
BIT_NOTCHES = 1
LOT_NOTCHES = 8
MAX_NOTCHES = 30
MAX_TYPE_CHARS = 200
MAX_OPEN_WORDS = 4
PAGE_FRACTION = 0.85     # share of the front window one "page" moves; the last lines stay visible for orientation
MAX_PAGES = 10

# ------------------------------------------------------------------ words

_POLITE = re.compile(
    r"^(?:(?:please|bitte|hey\s+spacedive|ok\s+spacedive|spacedive|can\s+you|could\s+you|would\s+you|"
    r"kannst\s+du|könntest\s+du|koenntest\s+du|mal|jetzt|now)[,\s]+)+", re.I)
_POLITE_END = re.compile(r"[,\s]+(?:please|bitte|mal|for\s+me|jetzt|now)$", re.I)
# A word that makes the phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(?:and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if|"
    r"und|dann|ins|im|an|auf|mit|für|fuer|von|vom|zu|zum|zur|nach|über|ueber|dass|wenn|bis|damit)\b|[,;:!?]", re.I)
_ARTICLE = re.compile(r"^(?:a|an|the|my|some|this|that|new|ein|eine|einen|der|die|das|den|mein|meine|neue|neuen)\b", re.I)

_DOWN = r"(?:down|runter|herunter|nach\s+unten|abwärts|abwaerts)"
_UP = r"(?:up|hoch|rauf|herauf|nach\s+oben|aufwärts|aufwaerts)"
_AMOUNT = (r"(?:\s+(?:by\s+|um\s+)?(?P<n>\d{1,3})(?:\s*(?:times|notches|steps|lines|mal|schritte|stufen|x))?"
           r"|\s+(?P<word>a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more|a\s+bit\s+more|ein\s+(?:kleines\s+)?bisschen|"
           r"ein\s+wenig|ein\s+stück|ein\s+stueck|etwas|viel|ganz\s+viel|weit|mehr))?")
_SCROLL_VERB = r"(?:scroll|scrolle|scrolll?en|scroll\s+mal)"
_SCROLLS = [
    # scroll down 5 | scroll nach unten ein bisschen
    re.compile(rf"^{_SCROLL_VERB}\s+(?P<dir>{_DOWN}|{_UP}){_AMOUNT}$", re.I),
    # 5 mal runterscrollen | ein bisschen nach unten scrollen | runter scrollen
    re.compile(rf"^(?:(?P<n>\d{{1,3}})\s*(?:mal|x|times)\s+|(?P<word>ein\s+(?:kleines\s+)?bisschen|ein\s+wenig|etwas|viel|"
               rf"ein\s+stück|ein\s+stueck|weiter)\s+)?(?P<dir>{_DOWN}|{_UP})\s*(?:scrollen|scrolln)$", re.I),
]
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+(?:the\s+)?|(?:zum|zu\s+dem|geh\s+zum|wechsle\s+zum)\s+)?(?:the\s+)?"
                  r"(?P<which>next|previous|prev|last|nächste[nr]?|naechste[nr]?|vorherige[nr]?|letzte[nr]?)\s+tab$", re.I)
_ZOOM = re.compile(r"^(?:zoom\s+(?P<a>in|out|rein|raus|hinein|heraus)|(?P<b>rein|raus|hinein|heraus)zoomen|"
                   r"(?P<c>vergrößern|vergroessern|verkleinern|größer|groesser|kleiner))$", re.I)
_CLICK = re.compile(r"^(?:(?P<what>double[\s-]?click|right[\s-]?click|click|doppel[\s-]?klick|rechts[\s-]?klick|klick|klicke|"
                    r"klicken|doppelklicken|rechtsklicken)(?:\s+(?:here|there|it|that|hier|da|dort|drauf))?|"
                    r"(?:hier|da|dort)\s+(?P<what2>klicken|doppelklicken|rechtsklicken))$", re.I)
_REPEAT_ONCE = re.compile(r"^(?:again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more|"
                          r"nochmal|noch\s+mal|nochmals|noch\s+einmal|weiter|mehr|weiter\s+scrollen)$", re.I)
_REPEAT_HALF = re.compile(r"^(?:(?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more|a\s+bit\s+more|"
                          r"noch\s+(?:ein\s+)?(?:bisschen|bißchen|wenig|stück|stueck|etwas)|ein\s+bisschen\s+mehr|etwas\s+mehr)$", re.I)
_COUNT_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "eine": 1, "ein": 1, "einer": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "fuenf": 5}
_PAGE_WORD = r"(?:pages?|screens?|screenfuls?|seiten?|bildschirm(?:seite)?n?)"
_PAGE_COUNT = (r"(?:(?P<half>half|halbe|eine\s+halbe)\s+(?:a\s+|of\s+a\s+)?|"
               r"(?P<pn>a|one|two|three|four|five|eine|ein|zwei|drei|vier|fünf|fuenf|\d{1,2})\s+(?:full\s+|whole\s+|ganze\s+)?)")
_PAGES = [
    # scroll down a page | go up two pages | scroll down half a page | move down one screen
    re.compile(rf"^(?:scroll|go|move|scrolle)\s+(?P<dir>{_DOWN}|{_UP})\s+(?:by\s+|um\s+)?{_PAGE_COUNT}{_PAGE_WORD}$", re.I),
    # scroll a page down | eine Seite runter | zwei Seiten nach oben scrollen | halbe Seite runter
    re.compile(rf"^(?:scroll\s+|scrolle\s+)?{_PAGE_COUNT}{_PAGE_WORD}\s+(?P<dir>{_DOWN}|{_UP})(?:\s*(?:scrollen|scrolln))?$", re.I),
]
# page down | Seite runter (a page of scrolling, not the Page Down key: that one needs the right focus)
_PAGE_BARE = re.compile(rf"^(?:page|seite)\s+(?P<dir>{_DOWN}|{_UP})$", re.I)
# another page | one more page | noch eine Seite. Not "next page": on the web that is a link to click.
_PAGE_AGAIN = re.compile(r"^(?:noch\s+eine\s+seite|(?:one\s+more|another)\s+(?:full\s+)?(?:page|screen))$", re.I)
_PRESS = re.compile(r"^(?:press|hit|tap|drück|drücke|drueck|druecke|drück\s+mal)\s+(?P<keys>.+)$", re.I)
_TYPE = re.compile(r"^(?:type|write|tippe|tipp|tippen|schreib|schreibe)\s+(?P<text>.+)$", re.I)
_OPEN = re.compile(r"^(?:open|launch|start|öffne|oeffne|starte|mach)\s+(?P<name>.+?)(?:\s+auf)?$"
                   r"|^(?P<name2>.+?)\s+(?:öffnen|oeffnen|starten|aufmachen)$", re.I)

FOLDERS: dict[str, str] = {
    "downloads": "downloads", "download": "downloads",
    "documents": "documents", "dokumente": "documents",
    "desktop": "desktop", "schreibtisch": "desktop",
    "pictures": "pictures", "bilder": "pictures", "photos folder": "pictures",
    "movies": "movies", "filme": "movies",
    "applications": "applications", "programme": "applications",
    "home": "home", "home folder": "home", "benutzerordner": "home", "privatordner": "home",
    "trash": "trash", "papierkorb": "trash", "bin": "trash",
}
_FOLDER_WORD = re.compile(r"[\s-]*(?:folder|ordner|directory|verzeichnis)$", re.I)
_APP_WORD = re.compile(r"\s+(?:app|application|programm)$", re.I)


@dataclass(frozen=True)
class Instant:
    kind: str                     # scroll | press | click | type | open_app | open_folder | repeat
    text: str = ""                # type: the text; open_app: the app; open_folder: the folder key
    key: str = ""                 # press: actions.SHORTCUTS format ("t", "code:36")
    mods: tuple[str, ...] = ()    # command / shift / option / control
    lines: int = 0                # scroll: + down, - up (wheel lines)
    button: str = "left"
    count: int = 1
    scale: float = 1.0            # how much of the last scroll to repeat ("again" = all of it, "a bit more" = half)
    pages: float = 0.0            # scroll by pages: + down, - up (the runner turns it into pixels of the window)

    def describe(self) -> str:
        k = self.kind
        if k in ("scroll", "repeat") and self.pages:
            d = "down" if self.pages > 0 else "up"
            n = abs(self.pages)
            return f"Scroll {d} half a page" if n == 0.5 else f"Scroll {d} {n:g} page" + ("s" if n != 1 else "")
        if k in ("scroll", "repeat"):
            d = "down" if self.lines > 0 else "up"
            return f"Scroll {d} {max(1, round(abs(self.lines) / NOTCH_LINES))}"
        if k == "press":
            from spacedive.act import named_keys

            return "Press " + named_keys.Combo(self.key, self.mods, 0, 0).label
        if k == "click":
            return {2: "Double-click"}.get(self.count, "Right-click" if self.button == "right" else "Click")
        if k == "type":
            return f"Type “{self.text}”"
        if k == "open_app":
            return f"Open {self.text}"
        if k == "open_folder":
            return f"Open {self.text.capitalize()}"
        return k


# ------------------------------------------------------------------ matching


def _clean(text: str) -> str:
    s = (text or "").strip().replace("’", "'")
    s = _POLITE.sub("", s)
    s = _POLITE_END.sub("", s.rstrip(" .!"))  # "…, please." too
    return s.rstrip(" .!").strip()


def _quoted(s: str) -> str | None:
    s = s.strip()
    for a, b in (('"', '"'), ("'", "'"), ("“", "”"), ("„", "“"), ("«", "»")):
        if len(s) >= 2 and s.startswith(a) and s.endswith(b):
            return s[len(a):-len(b)]
    return None


def _notches(n: str | None, word: str | None) -> int | None:
    if n:
        v = int(n)
        return v if 1 <= v <= MAX_NOTCHES else None
    if not word:
        return DEFAULT_NOTCHES
    w = word.lower()
    if re.search(r"\b(?:lot|viel|weit)\b", w):
        return LOT_NOTCHES
    if re.search(r"\b(?:more|mehr|weiter)\b", w) and "bit" not in w:
        return DEFAULT_NOTCHES
    return BIT_NOTCHES


def _keys(spec: str) -> tuple[str, tuple[str, ...]] | None:
    """"cmd+t", "command shift p", "Befehl T", "return", "the escape key" -> (key, mods)."""
    from spacedive.act import named_keys

    s = re.sub(r"^(?:the|die|der|das)\s+", "", spec.strip(), flags=re.I)
    s = re.sub(r"\s*(?:key|keys|taste|tasten)$", "", s, flags=re.I).strip()
    words = [w for w in re.split(r"\s*\+\s*|\s*-\s*(?=\w)|\s+(?:and|und|plus)\s+|\s+", s) if w]
    if not words or len(words) > 5:
        return None
    mods: list[str] = []
    key = ""
    for w in words:
        lw = w.lower()
        if lw in named_keys.MODS:
            m = named_keys.MODS[lw]
            if m not in mods:
                mods.append(m)
        elif key:
            return None  # two keys: not one chord
        elif lw in named_keys.NAMED:
            key = named_keys.NAMED[lw]
        elif lw in _KEY_EXTRA:
            key = _KEY_EXTRA[lw]
        elif len(w) == 1 and (w.isalnum() or w in ",./;\\=-[]`'"):
            key = lw
        else:
            return None
    if not key:
        return None
    order = ("control", "option", "shift", "command")
    return key, tuple(m for m in order if m in mods)


_KEY_EXTRA = {"eingabetaste": "code:36", "zeilenschalter": "code:36", "entertaste": "code:36", "löschen": "code:51",
              "loeschen": "code:51", "rücktaste": "code:51", "pfeil hoch": "code:126", "home": "code:115", "end": "code:119",
              "pageup": "code:116", "pagedown": "code:121", "equal": "="}


def _app_name(name: str, apps: Callable[[], list[str]]) -> str | None:
    low = name.lower()
    for a in apps():
        if a.lower() == low:
            return a
    if apps is _installed_apps:  # the real Mac: also the names apps carry in other languages ("Rechner")
        from spacedive.act import app_names

        return app_names.resolve(name)
    return None


def _recent_scroll(last: tuple | None, now: float | None) -> tuple[int, float]:
    """(lines, pages) of the previous instant scroll when it was under 15 s ago, else (0, 0.0)."""
    if not last or now is None or not 0 <= now - last[0] <= REPEAT_WINDOW_S:
        return 0, 0.0
    return int(last[1]), float(last[2]) if len(last) > 2 else 0.0


def match(text: str, *, last_scroll: tuple[float, int] | tuple[float, int, float] | None = None, now: float | None = None,
          apps: Callable[[], list[str]] | None = None) -> Instant | None:
    """The instant command `text` asks for, or None (send it to the router).

    `last_scroll` = (time, lines[, pages]) of the previous instant scroll. Repeats ("again", "a bit more")
    count only within 15 s of it. `apps` lists installed app names (default: spacedive.act.actions.installed_apps)."""
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 20:
        return None
    s = _clean(text)
    if not s:
        return None

    m = _TYPE.match(s)
    if m:
        body = m.group("text").strip()
        q = _quoted(body)
        if q is not None:
            body = q
        elif _ARTICLE.match(body) or _TASKY.search(body):
            return None  # "type a note to Lena": a task. Quote it to type it literally.
        if not body or len(body) > MAX_TYPE_CHARS or not body.isprintable():
            return None
        return Instant("type", text=body)

    low = s.lower()
    for rx in _SCROLLS:
        m = rx.match(low)
        if m:
            n = _notches(m.group("n"), m.group("word"))
            if n is None:
                return None
            sign = 1 if re.match(_DOWN, m.group("dir")) else -1
            return Instant("scroll", lines=sign * n * NOTCH_LINES)

    for rx in _PAGES:
        m = rx.match(low)
        if m:
            sign = 1 if re.match(_DOWN, m.group("dir")) else -1
            if m.group("half"):
                return Instant("scroll", pages=sign * 0.5)
            word = m.group("pn").lower()
            n = _COUNT_WORDS.get(word) or (int(word) if word.isdecimal() else 0)
            if not 1 <= n <= MAX_PAGES:
                return None
            return Instant("scroll", pages=float(sign * n))

    m = _PAGE_BARE.match(low)
    if m:
        return Instant("scroll", pages=1.0 if re.match(_DOWN, m.group("dir")) else -1.0)

    if _PAGE_AGAIN.match(low):
        lines, pages = _recent_scroll(last_scroll, now)
        return Instant("repeat", lines=lines, pages=pages) if lines or pages else Instant("scroll", pages=1.0)

    m = _TAB.match(low)
    if m:
        nxt = m.group("which").startswith(("next", "näch", "naech"))
        return Instant("press", key="code:48", mods=("control",) if nxt else ("control", "shift"))

    m = _ZOOM.match(low)
    if m:
        w = (m.group("a") or m.group("b") or m.group("c") or "").lower()
        zin = w in ("in", "rein", "hinein") or w.startswith(("vergr", "grö", "groe"))
        return Instant("press", key="=" if zin else "-", mods=("command",))

    m = _PRESS.match(s)
    if m:
        k = _keys(m.group("keys"))
        return Instant("press", key=k[0], mods=k[1]) if k else None

    m = _CLICK.match(low)
    if m:
        w = (m.group("what") or m.group("what2") or "").replace("-", "").replace(" ", "")
        if w.startswith("double") or w.startswith("doppel"):
            return Instant("click", count=2)
        if w.startswith("right") or w.startswith("rechts"):
            return Instant("click", button="right")
        return Instant("click")

    m = _OPEN.match(s)
    if m:
        name = (m.group("name") or m.group("name2") or "").strip()
        name = re.sub(r"^(?:the|my|den|die|das|meinen|meine|mein)\s+", "", name, flags=re.I).strip()
        if not name or _TASKY.search(name) or len(name.split()) > MAX_OPEN_WORDS:
            return None
        folder = _FOLDER_WORD.sub("", name).strip().lower()
        if _FOLDER_WORD.search(name) and folder in FOLDERS:  # "the Downloads folder", "Downloads-Ordner"
            return Instant("open_folder", text=FOLDERS[folder])
        app = _app_name(_APP_WORD.sub("", name).strip(), apps or _installed_apps)
        if app:  # an app wins over a folder of the same name
            return Instant("open_app", text=app)
        if folder in FOLDERS:  # "open Downloads"
            return Instant("open_folder", text=FOLDERS[folder])
        return None  # not an app or folder we know: the model decides ("open the invoice")

    half = bool(_REPEAT_HALF.match(low))
    if half or _REPEAT_ONCE.match(low):
        lines, pages = _recent_scroll(last_scroll, now)
        if pages:
            return Instant("repeat", pages=pages / 2 if half else pages, scale=0.5 if half else 1.0)
        if lines:
            v = lines if not half else int(math.copysign(max(1, math.ceil(abs(lines) / 2)), lines))
            return Instant("repeat", lines=v, scale=0.5 if half else 1.0)
    return None


def _installed_apps() -> list[str]:
    from spacedive.act import actions

    return actions.installed_apps()


# ------------------------------------------------------------------ running


class Hands(Protocol):
    def pointer(self) -> tuple[float, float] | None: ...
    def scroll(self, lines: int) -> None: ...
    def scroll_pixels(self, px: int) -> None: ...
    def page_height(self) -> float: ...
    def click(self, button: str, count: int) -> None: ...
    def press(self, key: str, mods: tuple[str, ...]) -> None: ...
    def type(self, text: str) -> None: ...
    def open_app(self, name: str, background: bool) -> None: ...
    def open_folder(self, key: str, background: bool) -> None: ...


class MacHands:
    """Real input. Scroll and click happen where the pointer already is, so the pointer never jumps."""

    def pointer(self) -> tuple[float, float] | None:
        try:
            import Quartz  # type: ignore

            p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
            return float(p.x), float(p.y)
        except Exception:  # noqa: BLE001
            return None

    def scroll(self, lines: int) -> None:
        import Quartz  # type: ignore

        sign = -1 if lines > 0 else 1  # wheel: negative = content moves up = "scroll down"
        left = abs(lines)
        while left > 0:
            step = min(NOTCH_LINES, left)
            ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, sign * step)
            synth_post(ev, Q=Quartz)
            left -= step
            time.sleep(0.004)

    def scroll_pixels(self, px: int) -> None:
        """A pixel-exact scroll (+ down) where the pointer is, in a few smooth steps."""
        import Quartz  # type: ignore

        steps = max(1, min(8, abs(px) // 120))
        sign = -1 if px > 0 else 1
        done = 0
        for i in range(steps):
            part = round(abs(px) * (i + 1) / steps) - done
            done += part
            ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 1, sign * part)
            synth_post(ev, Q=Quartz)
            time.sleep(0.008)

    def page_height(self) -> float:
        """The height of the front app's window (points), else of the main display."""
        try:
            import Quartz  # type: ignore

            from spacedive.act import actions

            pid = actions.frontmost_pid()
            opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
            for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
                if int(w.get("kCGWindowOwnerPID", -1)) == pid and int(w.get("kCGWindowLayer", 1)) == 0:
                    h = float((w.get("kCGWindowBounds") or {}).get("Height", 0))
                    if h > 120:
                        return h
            return float(Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size.height)
        except Exception:  # noqa: BLE001
            return 800.0

    def click(self, button: str, count: int) -> None:
        import Quartz  # type: ignore

        at = self.pointer()
        if at is None:
            raise RuntimeError("pointer position unknown")
        if button == "right":
            types, btn = (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp), Quartz.kCGMouseButtonRight
        else:
            types, btn = (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp), Quartz.kCGMouseButtonLeft
        for n in range(1, max(1, count) + 1):
            for t in types:
                ev = Quartz.CGEventCreateMouseEvent(None, t, at, btn)
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, n)
                synth_post(ev, Q=Quartz)
                time.sleep(0.01)

    def press(self, key: str, mods: tuple[str, ...]) -> None:
        from spacedive.act import actions

        actions.press_keys(key, list(mods))

    def type(self, text: str) -> None:
        from spacedive.act import actions

        actions.type_text(text)

    def open_app(self, name: str, background: bool) -> None:
        from spacedive.act import actions

        if background:
            subprocess.Popen(["/usr/bin/open", "-g", "-a", name])  # opens without coming forward
        elif not actions.focus_app(name, timeout=3.0):
            actions.open_app(name)

    def open_folder(self, key: str, background: bool) -> None:
        from spacedive.act import actions

        path = str(actions.FOLDERS.get(key, Path.home()))
        subprocess.Popen(["/usr/bin/open", *(["-g"] if background else []), path])


class FakeHands:
    """Records what would happen (tests, SPACEDIVE_FAST_FAKE=1). Never touches the Mac."""

    def __init__(self, at: tuple[float, float] | None = (500.0, 400.0)) -> None:
        self.at = at
        self.done: list[tuple] = []

    def pointer(self) -> tuple[float, float] | None:
        return self.at

    def scroll(self, lines: int) -> None:
        self.done.append(("scroll", lines))

    def scroll_pixels(self, px: int) -> None:
        self.done.append(("scroll_px", px))

    def page_height(self) -> float:
        return 1000.0

    def click(self, button: str, count: int) -> None:
        self.done.append(("click", button, count))

    def press(self, key: str, mods: tuple[str, ...]) -> None:
        self.done.append(("press", key, mods))

    def type(self, text: str) -> None:
        self.done.append(("type", text))

    def open_app(self, name: str, background: bool) -> None:
        self.done.append(("open_app", name, background))

    def open_folder(self, key: str, background: bool) -> None:
        self.done.append(("open_folder", key, background))


def default_hands() -> Hands:
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("SPACEDIVE_FAST_FAKE") == "1":
        return FakeHands()
    return MacHands()


_GATE_KIND = {"scroll": "scroll", "repeat": "scroll", "press": "key", "click": "click", "type": "type",
              "open_app": "open_app", "open_folder": "open_app"}


def _front_pid() -> int | None:
    try:
        from spacedive.act import actions

        return actions.frontmost_pid() or None
    except Exception:  # noqa: BLE001
        return None


def _front_app() -> str:
    try:
        from spacedive.act import actions

        return actions.frontmost_app()
    except Exception:  # noqa: BLE001
        return ""


class Runner:
    """Runs instant commands through the gate and the mode; remembers the last scroll for "again"."""

    def __init__(self, hands: Hands | None = None, *, clock: Callable[[], float] = time.monotonic,
                 gate: Callable[[str, str, str], bool] | None = None, show: Callable[[str, tuple[float, float] | None], None] | None = None,
                 apps: Callable[[], list[str]] | None = None, front: Callable[[], str] = _front_app) -> None:
        self._hands = hands
        self.clock = clock
        self.gate = gate or _broker_gate
        self.show = show or _show
        self.apps = apps
        self.front = front
        self.last_scroll: tuple[float, int, float] | None = None

    @property
    def hands(self) -> Hands:
        if self._hands is None:
            self._hands = default_hands()
        return self._hands

    def match(self, text: str) -> Instant | None:
        return match(text, last_scroll=self.last_scroll, now=self.clock(), apps=self.apps)

    def handle(self, text: str, *, dry: bool = False) -> str | None:
        """A reply when `text` was an instant command (it ran, was shown, or was not approved); None: not one."""
        inst = self.match(text)
        return None if inst is None else self.run(inst, dry=dry)

    def run(self, inst: Instant, *, dry: bool = False) -> str:
        from spacedive.act import run_mode

        mode = "dry_run" if dry else run_mode.current()
        label = inst.describe()
        if mode == "dry_run":
            self.show(label, self.hands.pointer())
            if inst.kind in ("scroll", "repeat"):
                self.last_scroll = (self.clock(), inst.lines, inst.pages)
            return f"[dry] {label}"
        target = _front_pid() if inst.kind in ("press", "type") else None  # keys only to this app (asked first)
        if not self.gate(_GATE_KIND[inst.kind], label, self.front()):
            return f"Not approved: {label}"
        background = mode == "background"
        h = self.hands
        k = inst.kind
        if k in ("scroll", "repeat") and inst.pages:
            h.scroll_pixels(page_pixels(inst.pages, h.page_height()))
            self.last_scroll = (self.clock(), 0, inst.pages)
        elif k in ("scroll", "repeat"):
            h.scroll(inst.lines)
            self.last_scroll = (self.clock(), inst.lines, 0.0)
        elif k == "press":
            from spacedive.act import actions

            with actions.keys_for(target):
                h.press(inst.key, inst.mods)
        elif k == "click":
            if h.pointer() is None:
                return "Point at what to click, then say “click”."
            h.click(inst.button, inst.count)
        elif k == "type":
            from spacedive.act import actions

            with actions.keys_for(target):
                h.type(inst.text)
        elif k == "open_app":
            h.open_app(inst.text, background)
        elif k == "open_folder":
            h.open_folder(inst.text, background)
        return label


def page_pixels(pages: float, height: float) -> int:
    """Signed pixels for `pages` of a window `height` points tall: 85 % of it per page, at least one notch."""
    px = max(40, round(abs(pages) * max(height, 120.0) * PAGE_FRACTION))
    return int(math.copysign(px, pages))


def _broker_gate(kind: str, label: str, app: str) -> bool:
    from spacedive import broker

    return broker.get().check(kind, label, app=app, route="instant")


def _show(label: str, at: tuple[float, float] | None) -> None:
    from spacedive.act import dry

    dry.show(label, at)
    print(f"  ◌ [dry] {label}" + (f" at ({at[0]:.0f}, {at[1]:.0f})" if at else ""), flush=True)
