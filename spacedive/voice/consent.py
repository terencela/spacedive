"""Spoken answers to an approval question: "yes, go", "let's go", "ja, mach", "no, don't".

Strict on purpose: a sentence is a yes only when every word in it says yes or is filler. "Yes, but to Anna" is not a
yes, it is a correction; anything unclear is never a yes."""
from __future__ import annotations

import re
import unicodedata

_YES = (
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "go", "go ahead", "go on", "go for it", "let's go", "lets go",
    "let us go", "continue", "proceed", "do it", "do that", "send it", "post it", "approve", "approved", "approve it",
    "allow", "allow it", "confirm", "confirmed", "fine", "correct", "right", "absolutely", "of course", "that's fine",
    "sounds good", "you can", "you can do it", "you can go", "please do",
    "ja", "jawohl", "jo", "jep", "klar", "sicher", "genau", "passt", "in ordnung", "mach", "mach das", "mach es",
    "mach weiter", "mach schon", "los", "los geht's", "weiter", "erlauben", "erlaubt", "bestätigt", "gerne",
    "oui", "vas y", "d'accord", "allez", "si", "sì", "sí", "vai", "va bene", "dale", "adelante", "claro", "sim",
    "pode", "да", "давай",
)
_FILLER = ("hey", "hi", "um", "uh", "uhm", "hm", "ah", "oh", "well", "so", "and", "just", "please", "now", "then",
           "spacedive", "thanks", "thank you", "i said", "i say", "ähm", "äh", "also", "bitte", "jetzt", "doch", "mal",
           "danke", "und", "s'il te plaît", "per favore", "por favor")
_NO = ("no", "nope", "nah", "no way", "don't", "don't do it", "don't do that", "do not", "not now", "stop", "cancel",
       "cancel it", "never mind", "leave it", "wait", "nein", "ne", "nee", "nicht", "nicht jetzt", "stopp", "abbrechen",
       "lass es", "lass das", "non", "annule", "annulla", "cancelar", "não", "нет")


def _plain(text: str) -> str:
    t = unicodedata.normalize("NFC", (text or "").replace("’", "'").lower())
    t = "".join(ch if ch.isalnum() or ch == "'" else " " for ch in t)
    return " ".join(t.split())


def _pattern(words: tuple[str, ...]) -> str:
    return "|".join(re.escape(_plain(w)) for w in sorted(words, key=len, reverse=True))


def _only(words: tuple[str, ...], text: str) -> bool:
    said = _plain(text)
    if not re.fullmatch(rf"(?:(?:{_pattern(words)}|{_pattern(_FILLER)})(?: |$))+", said):
        return False
    return bool(re.search(rf"(?:^| )(?:{_pattern(words)})(?: |$)", said))


def says_yes(text: str) -> bool:
    return _only(_YES, text)


def says_no(text: str) -> bool:
    return _only(_NO, text)
