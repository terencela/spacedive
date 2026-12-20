"""Read the selected text aloud: "read this aloud", "read the selection", "lies das vor", "lis la sélection".

The selected text is data, never a command: it is read from the focused element (Accessibility, AXSelectedText) and
spoken as it is. It never reaches the router, a model or the click loop, so "delete all files" selected on a page is
read out, not done. Secrets in it are hidden (spacedive/scrub.py), and at most MAX_CHARS characters are read.

"Read this aloud" with nothing selected falls through (None), so the camera route can still read a held-up page;
naming the selection with nothing selected says so.
"""
from __future__ import annotations

import re
from typing import Callable

MAX_CHARS = 4000

# Asking to hear it: a verb for reading plus "aloud", or a verb plus the selection.
_ALOUD = re.compile(
    r"\b(?:read|say|speak)\b[^.?!]{0,40}\b(?:aloud|out\s+loud|to\s+me|for\s+me)\b"
    r"|\b(?:lies|les|lese)\b[^.?!]{0,40}\bvor\b|\bvorlesen\b"
    r"|\b(?:lis|lire|lisez)\b[^.?!]{0,40}\b(?:à\s+voix\s+haute|tout\s+haut)\b"
    r"|\b(?:leggi|leggere|leggimi)\b[^.?!]{0,40}\b(?:ad\s+alta\s+voce)\b"
    r"|\b(?:lee|leer|léeme|leeme)\b[^.?!]{0,40}\b(?:en\s+voz\s+alta)\b"
    r"|\b(?:leia|ler|lê|leia-me)\b[^.?!]{0,40}\b(?:em\s+voz\s+alta)\b", re.I)
_SELECTION = re.compile(
    r"\b(?:selected|selection|highlighted|markiert\w*|auswahl|ausgewählt\w*|sélection(?:né|née|nés|nées)?|"
    r"selezionat[oaie]|selezione|seleccionad[oa]s?|selección|selecionad[oa]s?|seleção)\b", re.I)
_READ_VERB = re.compile(r"^\s*(?:please\s+|bitte\s+)?(?:read|lies|lis|leggi|lee|leia)\b", re.I)


def wants(utterance: str) -> bool:
    """Is this a request to hear the selected text? (No model call.)"""
    u = " ".join(str(utterance or "").split())
    if not u or len(u) > 120:
        return False
    if _ALOUD.search(u):
        return True
    return bool(_READ_VERB.search(u) and _SELECTION.search(u))


def _names_selection(utterance: str) -> bool:
    return bool(_SELECTION.search(utterance or ""))


def handle(utterance: str, read: Callable[[], str] | None = None) -> str | None:
    """The text to speak, a short line when the selection is named but empty, or None (nothing selected: let another
    route answer)."""
    if not wants(utterance):
        return None
    from spacedive import lang, safety, scrub

    try:
        raw = (read or safety._read_selection)() or ""
    except Exception:  # noqa: BLE001  (no answer from the app: the same as nothing selected)
        raw = ""
    text = " ".join(str(raw).split())
    if not text:
        if _names_selection(utterance):
            return lang.t("Es ist nichts markiert. Markiere Text und frag nochmal.",
                          "Nothing is selected. Select some text, then ask again.")
        return None
    text = scrub.text(text, str(utterance))
    if len(text) > MAX_CHARS:
        cut = text[:MAX_CHARS].rsplit(" ", 1)[0]
        text = cut + " …"
    return text


# ------------------------------------------------------------------ the last answer, in full, on the clipboard

_COPY = re.compile(
    r"^\s*(?:please\s+|bitte\s+)?(?:copy|kopier\w*|copie|copia|copiar)\s+"
    r"(?:(?:the|your|that|this|my|die|deine|diese|la|ta|cette|tua|questa|tu|esa|sua|essa)\s+)?(?:whole\s+|full\s+|ganze\s+)?"
    r"(?:answer|reply|response|antwort|réponse|risposta|respuesta|resposta)\b"
    r"|^\s*(?:please\s+)?copy\s+what\s+you\s+(?:said|just\s+said|wrote)\b", re.I)


def wants_copy(utterance: str) -> bool:
    """"Copy the answer", "kopiere die Antwort", "copie la réponse": the last reply, in full, to the clipboard."""
    u = " ".join(str(utterance or "").split())
    return bool(u) and len(u) <= 60 and bool(_COPY.search(u))


def _write_clipboard(text: str) -> bool:
    from spacedive import safety

    return safety.put_clipboard(text)  # every clipboard access lives in spacedive/safety.py


def copy_reply(last: str, write: Callable[[str], bool] | None = None) -> str:
    """Put the whole last reply on the clipboard; the line to say."""
    from spacedive import lang

    text = str(last or "").strip()
    if not text:
        return lang.t("Es gibt noch keine Antwort zum Kopieren.", "There is no answer to copy yet.")
    try:
        ok = (write or _write_clipboard)(text)
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        return lang.t("Ich konnte die Antwort nicht kopieren.", "I couldn't copy the answer.")
    return lang.t("Kopiert.", "Copied.")
