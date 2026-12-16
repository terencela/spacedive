"""Which intent answers run at once, and which go to the screen loop.

The intent model (spacedive/brain/brain.py) sorts a request into a closed set of actions before anything looks at the
screen. Its confidence does not tell a right answer from a wrong one. Measured on 79 everyday requests, three answers
each (tests/fixtures/inpage, scripts/bench_inpage.py): "geh zu meinen Kontakten" came back as open Contacts at 0.99,
"zeig mir meine Mitteilungen" as open Messages at 0.95, "play the first video" as play/pause at 0.98, "go to the jobs
page" as open jobs.com at 0.90, while the right "open linkedin" came at 0.63.

So an answer runs at once only when code can see it in the words:

* open an app: what is left after the verb and filler words is that app's name (its own, short or translated name);
* open a site: what is left is a known site, a domain or a URL (a URL keeps its path: linkedin.com/in/anna-meier);
* search, volume, media, system, folder, screenshot: their own words are said;
* nothing points into the page: no click verbs, no "the second result", no "the settings tab", no "scroll to X";
* confidence at least SURE. Wrong answers that pass the word checks came at 0.33 to 0.53, right ones at 0.63 or
  more, so SURE = 0.6 (SPACEDIVE_SURE).

Everything else becomes a screen task with ``screen_only``: the screen loop reads the app in front and finds the thing
there, in whatever language the app shows.
"""
from __future__ import annotations

import dataclasses
import os
import re
from typing import Any

SURE = float(os.environ.get("SPACEDIVE_SURE", "0.6"))
ADDRESSED = 0.6  # "none", yet clearly said to the computer: look at the screen instead of doing nothing

# Words that only carry the "open / go to" part of a request, in the languages the intent layer reads.
_VERBS = set("""open opens opening go goto visit launch start switch bring up pull show take me navigate load run get
please can could would you hey spacedive to now for
öffne öffnen oeffne geh gehe auf zu zur zum starte starten wechsle wechseln zeig zeige mir lade bitte mal jetzt
ouvre ouvrir va aller sur apri aprire vai su abre abra abrir ve ir para""".split())
_FILLERS = set("""the a an my app application program programme website site web page homepage home-page
die der das den dem des ein eine einen mein meine meinen meiner programm webseite seite
le la les l un une mon ma mes il lo gli el los las mi mis o os""".split())
_URL = re.compile(r"^(?:https?://)?(?:www\.)?(?P<host>[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})(?P<path>/\S*)?$", re.I)
_SITE_ALIASES = {"twitter": "twitter_x", "x": "twitter_x", "maps": "google_maps", "drive": "google_drive",
                 "calendar": "google_calendar", "docs": "google_docs", "hackernews": "hacker_news", "spotify": "spotify_web",
                 "marketplace": "facebook_marketplace"}

_SEARCH = re.compile(r"\b(?:search(?:es|ing)?|google|googel|look\s*up|such(?:e|t|en)?|recherche\w*|cherche\w*|cerca\w*|"
                     r"busca\w*|pesquis\w*)\b", re.I)
_WORDS = {
    "volume": re.compile(r"\b(?:volume|loud\w*|quiet\w*|mute|unmute|sound|laut\w*|leise\w*|stumm\w*|ton|son|volum\w*)\b", re.I),
    "media": re.compile(r"\b(?:play|pause|resume|stop|next|previous|skip|song|track|music|lied|titel|musik|spiel\w*|"
                        r"pausier\w*|weiter|nächst\w*|naechst\w*|vorherig\w*|zurück|chanson|musique|canzone|canción)\b", re.I),
    "screenshot": re.compile(r"\b(?:screen\s*shot|screenshot|bildschirmfoto|capture|bildschirmaufnahme)\b", re.I),
    "open_folder": re.compile(r"\b(?:downloads?|documents?|dokumente|desktop|schreibtisch|home|pictures|bilder|photos|"
                              r"movies|filme|applications|programme|trash|papierkorb|folder|ordner)\b", re.I),
}
_SYSTEM_WORDS = {
    "lock": re.compile(r"\b(?:lock|sperr\w*|verriegel\w*)\b", re.I),
    "sleep_display": re.compile(r"\b(?:sleep|schlaf\w*|ruhe\w*|display\s+off|bildschirm\s+aus)\b", re.I),
    "show_desktop": re.compile(r"\b(?:desktop|schreibtisch)\b", re.I),
    "toggle_dark_mode": re.compile(r"\b(?:dark|light|dunkel\w*|hell\w*)\b", re.I),
    "empty_trash": re.compile(r"\b(?:trash|bin|papierkorb)\b", re.I),
}

# Words that point at something inside the app in front.
_CLICK = re.compile(r"^(?:click|tap|klick\w*|tippe?\s+auf|press\s+on|hit\s+the|choose|pick|wähle|waehle|markier\w*|"
                    r"tick|untick|check|uncheck|select(?!\s+(?:all|everything)\b)|auswählen\s+(?!alles))\b", re.I)
_ORDINAL = re.compile(
    r"\b(?:first|second|third|fourth|fifth|sixth|last|top|1st|2nd|3rd|[4-9]th|erste[nmrs]?|zweite[nmrs]?|dritte[nmrs]?|"
    r"vierte[nmrs]?|fünfte[nmrs]?|letzte[nmrs]?|oberste[nmrs]?|premier|première|deuxième|primo|prima|secondo|seconda|"
    r"primero|primera|segundo|segunda)\s+(?:\w+\s+){0,1}?(?!(?:song|track|lied|titel|closed|tab|window|fenster)\b)\w+", re.I)
_UI_NOUN = re.compile(
    r"\b(?:the|this|that|die|den|das|dem|der)\s+(?:[\w'-]+\s+){1,3}?(?:tab|button|link|menu|section|results?|icon|option|entry|"
    r"item|row|checkbox|switch|toggle|dropdown|reiter|knopf|schaltfläche|menü|bereich|ergebnis(?:se)?|symbol|eintrag|"
    r"schalter|kästchen)\b"
    r"|\b(?:the|das|die|den)\s+(?:button|link|menu|menü|results?|ergebnis(?:se)?|comments?|kommentare?)\b", re.I)
_SHORTCUT_TAB = re.compile(r"\b(?:new|next|previous|prev|closed|this|current|neue[nmrs]?|nächste[nmrs]?|naechste[nmrs]?|"
                           r"vorherige[nmrs]?|diese[nmrs]?|aktuelle[nmrs]?)\s+(?:tab|window|fenster)\b", re.I)
_SCROLL_TO = re.compile(r"\bscroll\w*\s+(?:down\s+|up\s+|runter\s+|hoch\s+)?(?:to|zu|zum|zur|bis\s+zu\w*)\s+"
                        r"(?!(?:(?:the|den|die|das)\s+)?(?:top|bottom|end|start|beginning|anfang|ende|oben|unten)\b)\w+", re.I)


def points_in_page(utterance: str) -> bool:
    """Does the request name something inside the app in front ("click sign in", "the second result", "the settings
    tab", "scroll to the comments")? A shortcut's own words ("close this tab", "next tab", "select all") do not count."""
    u = _polite_off(utterance)
    if _CLICK.search(u) or _ORDINAL.search(u) or _SCROLL_TO.search(u):
        return True
    for m in _UI_NOUN.finditer(u):
        if not _SHORTCUT_TAB.search(m.group(0)):
            return True
    return False


def _polite_off(utterance: str) -> str:
    s = (utterance or "").strip().strip(" .!?\"'“”")
    return re.sub(r"^(?:(?:please|bitte|hey\s+spacedive|spacedive|can\s+you|could\s+you|kannst\s+du|mal)[,\s]+)+", "", s, flags=re.I)


def rest_words(utterance: str) -> str:
    """What is left after the verb and filler words: "öffne die Systemeinstellungen" → "systemeinstellungen",
    "go to my connections" → "connections"."""
    s = _polite_off(utterance).replace("’", "'")
    s = re.sub(r"\s+dot\s+", ".", s, flags=re.I)
    s = re.sub(r"\s*\.\s*(com|org|net|io|ch|de|fr|it|co|uk|app|dev|ai)\b", r".\1", s, flags=re.I)
    out = [w for w in re.split(r"[\s,]+", s) if w and w.lower().strip("!?.,") not in _VERBS | _FILLERS]
    return " ".join(w.strip("!?,") for w in out).strip()


def _app_names(app: str) -> set[str]:
    from spacedive.routes.script import ALIASES

    names = {app, *ALIASES.get(app, [])}
    parts = app.split()
    if len(parts) > 1 and len(parts[-1]) >= 4:
        names.add(parts[-1])  # "Google Chrome" → chrome, "System Settings" → settings, "Microsoft Word" → word
    return {n.casefold() for n in names}


def names_app(rest: str, app: str) -> bool:
    """Is `rest` exactly this app's name (own, short, or the name it carries in this Mac's language)?"""
    if not rest or not app or app == "none":
        return False
    low = rest.casefold()
    if low in _app_names(app) or low.replace(" ", "") in {n.replace(" ", "") for n in _app_names(app)}:
        return True
    try:
        from spacedive.act import app_names

        return app_names.resolve(rest) == app
    except Exception:  # noqa: BLE001  (no bundle index here: the plain names above decide)
        return False


def site_url(rest: str) -> tuple[str, str] | None:
    """(site, url) when `rest` is exactly a known site, a domain or a URL; a URL keeps its path."""
    from spacedive.act import actions

    r = rest.strip().rstrip("/") if rest else ""
    if not r or " " in r.strip() and "." in r:
        return None
    m = _URL.match(r)
    if m:
        host, path = m.group("host").lower(), m.group("path") or ""
        for site, url in actions.SITES.items():
            if url.split("//", 1)[1].removeprefix("www.").rstrip("/") == host.removeprefix("www.") and not path:
                return site, url
        scheme = "" if r.lower().startswith("http") else "https://"
        return host, scheme + r
    key = r.casefold().replace(" ", "_")
    key = _SITE_ALIASES.get(key.replace("_", ""), key)
    if key in actions.SITES and key != "other":
        return key, actions.SITES[key]
    squashed = {s.replace("_", ""): s for s in actions.SITES}
    if key.replace("_", "") in squashed:
        s = squashed[key.replace("_", "")]
        return s, actions.SITES[s]
    return None


# Pages of a few sites by their own fixed addresses: "go to my connections" with LinkedIn in front opens LinkedIn's
# connections page at once, whatever language the site shows. Only for the site in front or the site named.
SITE_PAGES: dict[str, dict[str, str]] = {
    "linkedin": {
        "connections|my connections|contacts|kontakte|kontakten|meine kontakte|relations|contatti|contactos":
            "https://www.linkedin.com/mynetwork/invite-connect/connections/",
        "my network|network|mein netzwerk|netzwerk|mon réseau|réseau": "https://www.linkedin.com/mynetwork/",
        "invitations|einladungen": "https://www.linkedin.com/mynetwork/invitation-manager/",
        "notifications|mitteilungen|benachrichtigungen|notifiche|notificaciones": "https://www.linkedin.com/notifications/",
        "messages|messaging|inbox|nachrichten|messagerie|messaggi|mensajes": "https://www.linkedin.com/messaging/",
        "jobs|job|stellen|emplois|lavoro|empleos": "https://www.linkedin.com/jobs/",
        "profile|profil|profilo|perfil": "https://www.linkedin.com/in/me/",
        "feed|home|startseite|accueil": "https://www.linkedin.com/feed/",
    },
    "youtube": {
        "subscriptions|abos|abonnements|abonnenten|iscrizioni|suscripciones": "https://www.youtube.com/feed/subscriptions",
        "history|watch history|verlauf|wiedergabeverlauf|historique|cronologia|historial": "https://www.youtube.com/feed/history",
        "watch later|später ansehen|spaeter ansehen|à regarder plus tard": "https://www.youtube.com/playlist?list=WL",
        "liked videos|videos i liked|mag ich|positiv bewertete videos": "https://www.youtube.com/playlist?list=LL",
    },
    "github": {"notifications|mitteilungen|benachrichtigungen": "https://github.com/notifications"},
}
_PAGE_NAMES = {"linkedin": "LinkedIn", "youtube": "YouTube", "github": "GitHub"}


def site_page(utterance: str, title: str = "") -> tuple[str, str] | None:
    """(label, url) of a known page of the site in front (its window title ends with the site) or of the site named
    ("show my messages on linkedin"); None when the words are more than the page's name."""
    rest = rest_words(utterance).casefold()
    named = None
    for site in SITE_PAGES:
        m = re.search(rf"\s*\b(?:on|auf|in|bei|sur|su|en)\s+{site}\b\s*$", rest)
        if m:
            named, rest = site, rest[:m.start()].strip()
    in_front = re.search(r"(?:\||-|–|—|·)\s*([\w ]{2,20})\s*$", title or "")
    site = named or (in_front.group(1).strip().casefold() if in_front else "")
    pages = SITE_PAGES.get(site)
    if not pages or not rest:
        return None
    for names, url in pages.items():
        if rest in names.split("|"):
            return f"{_PAGE_NAMES[site]} {names.split('|')[0]}", url
    return None


def front_title() -> str:
    """The focused window's title of the app in front ("" when it cannot be read)."""
    try:
        import ApplicationServices as AS  # type: ignore

        from spacedive.act import actions

        el = AS.AXUIElementCreateApplication(actions.frontmost_pid())
        err, win = AS.AXUIElementCopyAttributeValue(el, "AXFocusedWindow", None)
        if err == 0 and win is not None:
            err, t = AS.AXUIElementCopyAttributeValue(win, "AXTitle", None)
            return str(t or "") if err == 0 else ""
    except Exception:  # noqa: BLE001
        pass
    return ""


def _website(plan: Any, site: str, url: str) -> Any:
    args = {k: v for k, v in plan.args.items() if k in ("recommend", "message_seller", "addressed", "requires_generation")}
    return dataclasses.replace(plan, action="open_website", args={**args, "compound": False, "site": site, "url": url},
                               confidence=max(plan.confidence, SURE))


def _screen(plan: Any, why: str) -> Any:
    from spacedive import config

    args = {k: v for k, v in plan.args.items() if k in ("recommend", "message_seller", "addressed", "requires_generation")}
    args.update(compound=False, screen_only=True, settled=why)
    return dataclasses.replace(plan, action="task", args=args, confidence=max(plan.confidence, config.ACTION_MIN_CONFIDENCE))


def settle(plan: Any, front: str | None = None, title: str | None = None) -> Any:
    """The plan to run: unchanged when it is exact, a known site or URL when the words say one, else a screen task.
    `front`/`title`: the app in front and its window title (read here when None and a browser is in front)."""
    act = plan.action
    u = plan.utterance or ""
    if act in ("stop", "no_model") or not u.strip():
        return plan
    if plan.args.get("compound"):  # each part is settled on its own when the command is split (spacedive/main.py handle)
        return plan
    rest = rest_words(u)
    if act not in ("type_text", "shortcut", "scroll", "volume", "media", "screenshot") and not points_in_page(u):
        from spacedive.see.desktop import BROWSERS

        if title is None:
            title = front_title() if (front or "").lower() in BROWSERS else ""
        page = site_page(u, title if (front or "").lower() in BROWSERS else "")
        if page is not None:  # "go to my connections" on LinkedIn: that page's own address, at once
            label, url = page
            return _website(plan, label, url)
    site = site_url(rest) if starts_like_go(u) else None
    if act == "open_app" and names_app(rest, str(plan.args.get("app") or "")) and plan.confidence >= SURE:
        return plan
    if site is not None and act != "open_app":  # "go to linkedin.com/in/anna-meier": that exact address, at once
        return _website(plan, *site)
    if act == "open_app" and site is not None:  # "open linkedin": no such app here, but a site it knows
        return _website(plan, *site)
    if act == "none":
        if float(plan.args.get("addressed") or 0) >= ADDRESSED and plan.answers:
            return _screen(plan, "none, but said to the computer")
        return plan
    if act == "task":
        if points_in_page(u) and not plan.args.get("screen_only"):
            return dataclasses.replace(plan, args={**plan.args, "screen_only": True, "settled": "points into the page"})
        return plan
    if act in ("open_app", "open_website"):
        return _screen(plan, f"{act} not named in the words")
    if points_in_page(u):
        return _screen(plan, "points into the page")
    if act == "web_search" and not searches(u):
        return _screen(plan, "no search word")
    if act in _WORDS and not _WORDS[act].search(u):
        return _screen(plan, f"no {act} word")
    if act == "system":
        words = _SYSTEM_WORDS.get(str(plan.args.get("op")))
        if words is None or not words.search(u):
            return _screen(plan, "no system word")
    if plan.confidence < SURE:
        return _screen(plan, f"unsure ({plan.confidence:.2f})")
    return plan


_GO = re.compile(r"^(?:go|goto|visit|open|launch|pull|bring|take|navigate|load|show|öffne|oeffne|geh|gehe|lade|zeig|ouvre|va|"
                 r"apri|vai|abre|abra|ve)\b|^[\w.-]+\.[a-z]{2,}\b", re.I)


def starts_like_go(utterance: str) -> bool:
    """Starts with an open / go-to verb, or is just an address."""
    return bool(_GO.search(_polite_off(utterance)))


def searches(utterance: str) -> bool:
    return bool(_SEARCH.search(utterance or ""))
