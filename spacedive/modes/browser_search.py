"""Open Google and run a query: preferred browser + navigate + type.

Prefer Google Chrome, then other Chromium/Safari.
Uses open_app + address_bar once (accessibility helper keyboard path), not a
one-shot `open https://…` shell for the search results URL. One activate only.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from spacedive.act import actions

# Chrome first — no Arc on this machine.
_CANDIDATES = ("Google Chrome", "Brave Browser", "Dia", "Safari", "Microsoft Edge", "Firefox", "Arc")
_CMD_PREFIX = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)?"
    r"(?:google(?:\s+search)?|search(?:\s+(?:on\s+)?google)?|look\s*up|find|show\s+me|pull\s+up)"
    r"(?:\s+for)?\s+",
    re.I,
)


def preferred_browser() -> str:
    for name in _CANDIDATES:
        if Path(f"/Applications/{name}.app").exists():
            return name
    return "Safari"


def clean_query(query: str) -> str:
    """Strip command words Spacedive may leave in the candidate (e.g. 'search Norbert Wiener')."""
    q = " ".join((query or "").split()).strip()
    q = _CMD_PREFIX.sub("", q).strip(" .,!?")
    if q.lower().startswith("search "):
        q = q[7:].strip()
    return q


def open_google() -> str:
    """Bring preferred browser front once and navigate to google.com."""
    app = preferred_browser()
    # open_app + one focus wait — not a second activate later.
    if not actions.focus_app(app, timeout=3.0):
        actions.open_app(app)
        time.sleep(0.6)
    time.sleep(0.25)
    actions.press("address_bar")
    time.sleep(0.12)
    actions.type_text("https://www.google.com")
    actions.press("enter")
    from spacedive.lang import t

    return t("Google in {app} geöffnet.", "Opened Google in {app}.", app=app)


def google_query(query: str) -> str:
    """Fill the search query in the already-open browser and submit. No second activate."""
    q = clean_query(query)
    if not q:
        from spacedive.lang import t

        return t("Die Suche ist leer.", "Empty query.")
    time.sleep(0.35)
    # Omnibox / search box on google.com — do not focus_app again (one activate rule).
    actions.press("address_bar")
    time.sleep(0.12)
    actions.type_text(q)
    actions.press("enter")
    from spacedive.lang import t

    return t("Ich suche bei Google nach {q}.", "Searching Google for {q}.", q=q)


def google_search(query: str) -> str:
    """Full path: open Chrome once → Google → fill query. Used by execute(web_search)."""
    open_reply = open_google()
    time.sleep(0.45)
    search_reply = google_query(query)
    return f"{open_reply} {search_reply}"
