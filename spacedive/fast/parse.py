"""Turn a short spoken command into key steps, with no model call.

    parse("3 times up")              -> [Step("up", times=3)]
    parse("dreimal hoch")            -> [Step("up", times=3)]
    parse("up up left")              -> [Step("up"), Step("up"), Step("left")]
    parse("hold left for 2 seconds") -> [Step("left", hold_s=2.0)]
    parse("open the folder up there")        -> None  (strict: every word must be a command word)
    parse("open the folder up there", strict=False) -> [Step("up")]  (game mode: command words anywhere)

Strict mode is for the normal talk key: the whole sentence must be a short command,
otherwise it goes to the router as before. Loose mode is for game mode.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from spacedive.fast import words as W

MAX_TIMES = 20  # one step, "50 times up" is cut to 20
MAX_PRESSES = 40  # one normal-mode sentence, all steps together (game mode: per step only)
MAX_HOLD_S = 10.0
MAX_TOKENS_STRICT = 14
DEFAULT_TIMED_HOLD_S = 1.0  # "hold left for a second" / "hold left seconds"


@dataclass(frozen=True)
class Step:
    key: str  # key spec: "up", "space", "cmd+z", "w"; "release" lets held keys go
    times: int = 1
    hold_s: float | None = None  # None: tap. A number: hold that long. HOLD_OPEN: hold until "release" (capped).
    hold: bool = False
    word: str = ""  # what was said, for the pill

    def describe(self) -> str:
        name = self.key.replace("_", " ")
        if self.key == "release":
            return "release"
        if self.hold:
            return f"hold {name}" + (f" {self.hold_s:g} s" if self.hold_s else "")
        return name if self.times == 1 else f"{name} ×{self.times}"


@dataclass
class Item:
    kind: str  # key | num | numtimes | times | hold | release | unit | filler | unknown
    value: object = None
    text: str = ""


@dataclass
class Lexicon:
    """phrase (tuple of words) -> Item. Built once; custom words make a merged copy."""

    phrases: dict[tuple[str, ...], Item] = field(default_factory=dict)
    longest: int = 1

    def add(self, phrase: str, item: Item) -> None:
        toks = tuple(normalize(phrase).split())
        if not toks:
            return
        self.phrases[toks] = item
        self.longest = max(self.longest, len(toks))

    def merged(self, custom: dict[str, str]) -> "Lexicon":
        out = Lexicon(dict(self.phrases), self.longest)
        for phrase, key in custom.items():
            out.add(phrase, Item("key", key, phrase))
        return out


_SPLIT_NUM = re.compile(r"(?<=\d)(?=[a-z])|(?<=[a-z])(?=\d)")
_NON_WORD = re.compile(r"[^a-z0-9. ]+")


@lru_cache(maxsize=2048)
def normalize(text: str) -> str:
    """Lower case, accents off, punctuation off, digits split from letters ("3x" -> "3 x")."""
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    s = s.replace("×", " x ").replace("'", " ").replace("’", " ").replace("-", " ").replace("_", " ")
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)  # German "1,5 Sekunden"
    s = _NON_WORD.sub(" ", s)
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)  # keep decimal points only
    s = _SPLIT_NUM.sub(" ", s)
    return " ".join(s.split())


def _build_base() -> Lexicon:
    lex = Lexicon()
    for f in W.FILLERS:
        lex.add(f, Item("filler", None, f))
    for w, n in W.NUMBERS.items():
        lex.add(w, Item("num", n, w))
    for w, n in W.NUMBER_TIMES.items():
        lex.add(w, Item("numtimes", n, w))
    for w in W.TIMES_WORDS:
        lex.add(w, Item("times", None, w))
    for w in W.SECOND_WORDS:
        lex.add(w, Item("unit", None, w))
    for w in W.HOLD_WORDS:
        lex.add(w, Item("hold", None, w))
    for w in W.RELEASE_WORDS:
        lex.add(w, Item("release", None, w))
    for key, phrases in W.KEY_WORDS.items():
        for p in phrases:
            lex.add(p, Item("key", "cmd+z" if key == "undo" else key, p))
    return lex


BASE = _build_base()


@lru_cache(maxsize=1)
def _game_base() -> Lexicon:
    lex = Lexicon(dict(BASE.phrases), BASE.longest)
    for alias, word in W.GAME_ALIASES.items():
        item = BASE.phrases.get((word,))
        if item is not None:
            lex.add(alias, Item(item.kind, item.value, alias))
    return lex


def lex(text: str, lexicon: Lexicon) -> list[Item]:
    """Greedy longest match ("page down" before "down"). Numbers are read as numbers."""
    toks = normalize(text).split()
    out: list[Item] = []
    i = 0
    while i < len(toks):
        hit = None
        for n in range(min(lexicon.longest, len(toks) - i), 0, -1):
            item = lexicon.phrases.get(tuple(toks[i : i + n]))
            if item is not None:
                hit = (item, n)
                break
        if hit is not None:
            out.append(hit[0])
            i += hit[1]
            continue
        tok = toks[i]
        try:
            out.append(Item("num", float(tok), tok))
        except ValueError:
            out.append(Item("unknown", None, tok))
        i += 1
    return out


def viable(text: str, lexicon: Lexicon = BASE) -> bool:
    """Every word is a command word (the sentence may still be unfinished: "three times")."""
    items = lex(text, lexicon)
    return bool(items) and len(items) <= MAX_TOKENS_STRICT and all(i.kind != "unknown" for i in items)


def _count(n: object) -> int:
    try:
        v = int(round(float(n)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1
    return max(1, min(MAX_TIMES, v))


def parse(text: str, *, strict: bool = True, custom: dict[str, str] | None = None, lexicon: Lexicon | None = None) -> list[Step] | None:
    """Key steps, or None when this is not a short command (strict) / has no command word (loose)."""
    if lexicon is None:
        base = BASE if strict else _game_base()
        lexicon = base.merged(custom) if custom else base
    items = lex(text, lexicon)
    if not items:
        return None
    if strict and (len(items) > MAX_TOKENS_STRICT or any(i.kind == "unknown" for i in items)):
        return None
    if strict and any(i.kind == "release" for i in items):
        return _parse_release(items, strict)
    if strict and any(i.kind == "hold" for i in items):
        return _parse_hold(items, strict)
    return _parse_sequence(items, strict)  # game mode: hold / release are steps inside a long sequence


def _parse_release(items: list[Item], strict: bool) -> list[Step] | None:
    """"release" / "loslassen" / "release left": let held keys go. `word` names the key, empty = all."""
    keys = [i for i in items if i.kind == "key"]
    if strict and (len(keys) > 1 or any(i.kind not in ("release", "key", "filler") for i in items)):
        return None
    return [Step("release", word=str(keys[0].value) if keys else "")]


def _parse_hold(items: list[Item], strict: bool) -> list[Step] | None:
    keys = [i for i in items if i.kind == "key"]
    if not keys:
        return None
    if strict and len(keys) != 1:
        return None
    nums = [i for i in items if i.kind == "num"]
    has_unit = any(i.kind == "unit" for i in items)
    if strict and any(i.kind in ("times", "numtimes") for i in items):
        return None
    if strict and nums and not has_unit:
        return None  # "hold left 2" is not clear
    if strict and len(nums) > 1:
        return None
    dur: float | None = None
    if nums and has_unit:
        dur = float(nums[0].value)  # type: ignore[arg-type]
    elif has_unit:
        dur = DEFAULT_TIMED_HOLD_S
    if dur is not None:
        dur = max(0.05, min(MAX_HOLD_S, dur))
    k = keys[0]
    return [Step(str(k.value), hold_s=dur, hold=True, word=k.text)]


def _parse_sequence(items: list[Item], strict: bool) -> list[Step] | None:
    steps: list[Step] = []
    counted: list[bool] = []
    pending: int | None = None
    hold_next = False
    prev_kind = ""  # last meaningful item kind ("key": a count may still attach to it, "held": a duration may)
    i = 0
    while i < len(items):
        it = items[i]
        nxt = items[i + 1] if i + 1 < len(items) else None
        if it.kind == "key" and hold_next:  # game mode: "hold right"
            steps.append(Step(str(it.value), hold=True, word=it.text))
            counted.append(True)
            hold_next = False
            pending = None
            prev_kind = "held"
        elif it.kind == "key":
            steps.append(Step(str(it.value), times=pending or 1, word=it.text))
            counted.append(pending is not None)
            pending = None
            prev_kind = "key"
        elif it.kind == "hold":  # only in game mode (strict mode has its own hold parser)
            hold_next = True
            prev_kind = ""
        elif it.kind == "release":  # game mode: lets go of every held key; a key word after it is its own command
            steps.append(Step("release", word=""))
            counted.append(True)
            prev_kind = ""
        elif prev_kind == "held" and it.kind in ("num", "unit"):  # "hold right for 2 seconds"
            secs = DEFAULT_TIMED_HOLD_S
            if it.kind == "num" and nxt is not None and nxt.kind == "unit":
                secs = float(it.value)  # type: ignore[arg-type]
                i += 1
            elif it.kind == "num":
                i += 1
                continue  # a number with no unit yet: wait for "seconds"
            last = steps[-1]
            steps[-1] = Step(last.key, hold=True, hold_s=max(0.05, min(MAX_HOLD_S, secs)), word=last.word)
            prev_kind = ""
        elif it.kind in ("num", "numtimes", "times"):
            n: int | None = None
            if it.kind == "numtimes":
                n = _count(it.value)
            elif it.kind == "num" and nxt is not None and nxt.kind == "times":
                n = _count(it.value)
                i += 1
            elif it.kind == "times" and nxt is not None and nxt.kind == "num":  # "up x 3"
                n = _count(nxt.value)
                i += 1
            elif it.kind == "num" and (nxt is None or nxt.kind in ("key", "filler")):
                n = _count(it.value)  # "3 up", "up 3"
            elif not strict:
                prev_kind = ""
                i += 1
                continue
            else:
                return None
            if prev_kind == "key" and steps and not counted[-1] and (nxt is None or nxt.kind != "key" or it.kind != "num"):
                last = steps[-1]
                steps[-1] = Step(last.key, times=n, word=last.word)
                counted[-1] = True
                prev_kind = ""
            elif pending is None:
                pending = n
                prev_kind = "count"
            elif strict:
                return None
        elif it.kind == "unit":
            if strict:
                return None
            prev_kind = ""
        elif it.kind == "unknown":
            prev_kind = ""
            pending = None
        # fillers keep adjacency ("up please 3 times" is still up ×3)
        i += 1
    if strict and pending is not None:
        return None  # "three times" with no key yet
    if not steps:
        return None
    if not strict:
        return steps  # game mode: a long session keeps growing; de-dup decides what is new
    total = 0
    out: list[Step] = []
    for s in steps:
        if total >= MAX_PRESSES:
            break
        t = min(s.times, MAX_PRESSES - total)
        total += t
        out.append(s if t == s.times else Step(s.key, times=t, word=s.word))
    return out


def describe(steps: list[Step]) -> str:
    return ", ".join(s.describe() for s in steps)
