"""What this build can do. A request for something outside it gets one plain line and no model call.

The full build does everything, so there `outside()` is always None. A smaller build (tools/make_public.py) leaves
out Office work, routines and background jobs, helpers and suggestions, memory, connected accounts, the camera and
games; asking for one of those answers "I can't do that here." instead of starting the click loop.
"""
from __future__ import annotations

import re

FULL = False

_OUTSIDE = re.compile("|".join([
    # Office work: slides, cells, formulas
    r"\b(?:slides?|folien?|diapositivas?|diapositives?|spreadsheets?|tabellenblatt|formulas?|formeln?|pivot)\b",
    r"\b(?:cells?|zellen?)\s+[a-z]{1,2}\d{1,5}\b",
    # Routines, background jobs, helpers, suggestions
    r"\b(?:every\s+(?:day|morning|evening|night|week|weekday|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"each\s+(?:day|morning|week)|daily|weekdays|jeden\s+(?:tag|morgen|abend|montag|dienstag|mittwoch|donnerstag|freitag|"
    r"samstag|sonntag)|täglich|werktags|in\s+the\s+background|im\s+hintergrund|routines?)\b",
    r"^\s*(?:spacedive|autodo)\s+agent\b",
    r"\b(?:create|make|add|erstell\w*)\s+(?:me\s+|mir\s+)?(?:a\s+|an\s+|einen?\s+)?(?:new\s+|neuen?\s+)?(?:helper|helfer)\b",
    r"^\s*(?:show\s+(?:me\s+)?)?(?:suggestions|vorschläge|what\s+do\s+you\s+suggest)\b",
    # Memory and habits
    r"^\s*(?:hey\s+spacedive[,\s]+)?(?:please\s+|bitte\s+)?(?:remember|merke?\s+dir|keep\s+in\s+mind|forget\s+(?!it\b)|vergiss\s+(?!es\b))",
    # Connected accounts, the camera, games
    r"\b(?:gmail|google\s+(?:calendar|kalender|drive|docs|sheets))\b",
    r"\b(?:what\s+am\s+i\s+holding|was\s+halte\s+ich|camera|webcam|kamera)\b",
    r"\b(?:sudoku|2048|chess|schach)\b",
]), re.I)
# Reminders and calendar events repeat in their own apps: "remind me every Monday …" stays a reminder.
_OWN_APP = re.compile(r"\b(?:remind|reminder|erinner\w*|calendar|kalender|termin|event|note|notiz)\b", re.I)
_REPEAT = re.compile(r"\b(?:every|each|daily|weekdays|jeden|täglich|werktags)\b", re.I)


def outside(utterance: str) -> bool:
    """True when this build cannot do what was asked (never in the full build). No model call."""
    if FULL:
        return False
    u = utterance or ""
    m = _OUTSIDE.search(u)
    if m is None:
        return False
    if _REPEAT.search(m.group(0)) and _OWN_APP.search(u):
        return False
    return True


def line() -> str:
    from spacedive import lang

    return lang.t("Das kann ich hier nicht.", "I can't do that here.")
