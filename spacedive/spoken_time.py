"""Clock times as speech-to-text writes them, made into digits: "ten thirty" → 10:30, "at 10 30" → at 10:30,
"at 1030" → at 10:30, "half past ten" → 10:30, "quarter to eleven" → 10:45, "halb elf" → 10:30,
"viertel nach zehn" → 10:15, "zehn Uhr dreißig" → 10:30.

Speech never writes the colon, so "move it to Friday at ten thirty" reached the parsers without a time. Only clock
shapes are changed: a word-number becomes a time only after "at"/"um"/"à" or before am/pm/o'clock/Uhr, or in the
half/quarter/past/to/halb/viertel shapes; "ten thirty files" stays as it is.
"""
from __future__ import annotations

import re

_HOURS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
          "eleven": 11, "twelve": 12, "noon": 12, "midnight": 0,
          "eins": 1, "ein": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "fuenf": 5, "sechs": 6, "sieben": 7, "acht": 8,
          "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12, "zwoelf": 12}
_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}
_TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
          "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50}
_DE_MIN = {"fünf": 5, "fuenf": 5, "zehn": 10, "fünfzehn": 15, "fuenfzehn": 15, "zwanzig": 20, "dreißig": 30, "dreissig": 30,
           "vierzig": 40, "fünfundvierzig": 45, "fuenfundvierzig": 45, "fünfzig": 50, "fuenfzig": 50}

_H = "|".join(sorted(_HOURS, key=len, reverse=True))
_MIN_EN = (r"(?:oh\s+(?:" + "|".join(_UNITS) + r")|(?:" + "|".join(_TENS) + r")(?:[\s-](?:" + "|".join(_UNITS) + r"))?|"
           + "|".join(_TEENS) + r")")
_SUFFIX = r"(?:a\.?m\.?|p\.?m\.?|o'?clock|uhr)"
_AT = r"(?:at|um|à|a\s+las|alle|às|@)"


def _minutes_en(words: str) -> int | None:
    w = re.sub(r"[\s-]+", " ", words.lower()).strip()
    if w.startswith("oh "):
        return _UNITS.get(w[3:])
    if w in _TEENS:
        return _TEENS[w]
    parts = w.split(" ")
    if parts[0] in _TENS:
        return _TENS[parts[0]] + (_UNITS.get(parts[1], 0) if len(parts) > 1 else 0)
    return None


def _clock(h: int, m: int) -> str:
    return f"{h}:{m:02d}"


def normalize(text: str) -> str:
    """`text` with spoken clock times written as digits (h:mm). Everything else unchanged."""
    s = str(text or "")
    if not s:
        return s

    def hour(word: str) -> int:
        return _HOURS[word.lower()]

    # half past ten, quarter past ten, twenty past ten, quarter to eleven, ten to eleven
    s = re.sub(rf"\b(half|quarter|a\s+quarter|twenty[\s-]five|twenty|ten|five)\s+(past|after|to|before)\s+({_H})\b",
               lambda m: _past_to(m.group(1), m.group(2), hour(m.group(3))), s, flags=re.I)
    # halb elf (= 10:30), viertel nach zehn, viertel vor elf, dreiviertel elf
    s = re.sub(rf"\bhalb\s+({_H})\b", lambda m: _clock((hour(m.group(1)) - 1) % 12 or 12, 30), s, flags=re.I)
    s = re.sub(rf"\bviertel\s+nach\s+({_H})\b", lambda m: _clock(hour(m.group(1)), 15), s, flags=re.I)
    s = re.sub(rf"\b(?:viertel\s+vor|dreiviertel)\s+({_H})\b", lambda m: _clock((hour(m.group(1)) - 1) % 12 or 12, 45),
               s, flags=re.I)
    # zehn Uhr dreißig, 10 Uhr 30
    s = re.sub(rf"\b({_H}|\d{{1,2}})\s+uhr\s+(\d{{1,2}}|{'|'.join(sorted(_DE_MIN, key=len, reverse=True))})\b",
               lambda m: _de_clock(m.group(1), m.group(2)), s, flags=re.I)
    # ten thirty, ten oh five, ten forty-five (after "at", or followed by am/pm)
    s = re.sub(rf"\b({_AT}\s+)({_H})\s+({_MIN_EN})\b", lambda m: m.group(1) + _word_clock(m.group(2), m.group(3)) if
               _minutes_en(m.group(3)) is not None else m.group(0), s, flags=re.I)
    s = re.sub(rf"\b({_H})\s+({_MIN_EN})(\s*{_SUFFIX})", lambda m: _word_clock(m.group(1), m.group(2)) + m.group(3) if
               _minutes_en(m.group(2)) is not None else m.group(0), s, flags=re.I)
    # at ten, at ten pm, ten o'clock
    s = re.sub(rf"\b({_AT}\s+)({_H})\b(?!\s*(?:minutes?|hours?|days?|items?|times?))",
               lambda m: m.group(1) + str(hour(m.group(2))), s, flags=re.I)
    s = re.sub(rf"\b({_H}|\d{{1,2}})\s*o'?clock\b", lambda m: _clock(int(m.group(1)) if m.group(1).isdigit() else hour(m.group(1)), 0)
               if (int(m.group(1)) if m.group(1).isdigit() else 0) <= 23 else m.group(0), s, flags=re.I)
    s = re.sub(rf"\b({_H})(\s*(?:uhr|a\.?m\.?|p\.?m\.?))", lambda m: str(hour(m.group(1))) + m.group(2), s, flags=re.I)
    # at 10 30, at 1030 (digits as speech writes them)
    s = re.sub(rf"\b({_AT}\s+)(\d{{1,2}})\s+([0-5]\d)\b", lambda m: m.group(1) + _checked(m.group(2), m.group(3), m.group(0)),
               s, flags=re.I)
    s = re.sub(rf"\b({_AT}\s+)(\d{{1,2}})([0-5]\d)\b(?!\s*(?:€|\$|%|chf|eur|usd|dollars?|euros?|francs?))",
               lambda m: m.group(1) + _checked(m.group(2), m.group(3), m.group(0)), s, flags=re.I)
    return s


def _checked(h: str, m: str, original: str) -> str:
    hh, mm = int(h), int(m)
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return _clock(hh, mm)
    return original.split(None, 1)[1] if " " in original else original


def _word_clock(h: str, m: str) -> str:
    return _clock(_HOURS[h.lower()], _minutes_en(m) or 0)


def _de_clock(h: str, m: str) -> str:
    hh = int(h) if h.isdigit() else _HOURS[h.lower()]
    mm = int(m) if m.isdigit() else _DE_MIN[m.lower()]
    return _clock(hh, mm) if 0 <= hh <= 23 and 0 <= mm <= 59 else f"{h} Uhr {m}"


def _past_to(amount: str, way: str, h: int) -> str:
    a = re.sub(r"[\s-]+", " ", amount.lower())
    mins = {"half": 30, "quarter": 15, "a quarter": 15, "twenty five": 25, "twenty": 20, "ten": 10, "five": 5}[a]
    if way.lower() in ("past", "after"):
        return _clock(h, mins)
    return _clock((h - 1) % 12 or 12, 60 - mins)
