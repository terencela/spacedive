"""Spacedive intent layer.

One HTTP request per utterance: a speculative fan-out of every question the
executor could need. Spacedive never generates text; every free-text value (text to
type, search query, domain) is produced as *candidates* in code and Spacedive selects
the right one (docs: "select instead of generate").
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from spacedive.act import actions
from spacedive import config

ACTIONS: dict[str, str] = {
    "open_app": "Launch, open, switch to, or bring up an application program on the Mac (for example Chrome, Cursor, Slack, Finder, Terminal, Notes)",
    "open_website": "Go to a website or web page by name or domain, with no search query (for example 'go to youtube', 'open reddit', 'pull up gmail')",
    "web_search": "Search for something on the web or on a specific site: Google it, look it up, find videos of, search YouTube for, search Amazon for. Not typing into a search box already shown in the app in front (that is type_text or task)",
    "type_text": "Type, write, dictate, or enter some text into whatever is currently focused (also 'type X in the search box and press enter')",
    "new_item": "Create something new inside an app: a new note, document, file, tab, window, message, email, or page (for example 'new note', 'open a new note in the notes app', 'make a new note called groceries', 'new document')",
    "shortcut": "Press a single key or keyboard shortcut: enter, escape, tab, copy, paste, undo, save, select all, new tab, close tab, reload, go back, quit the app, switch app, and similar. A key combination followed by more to do (press command K and go to Settings) is a task",
    "scroll": "Scroll the current page or document up or down, to the top or bottom",
    "volume": "Change the Mac's system sound volume: louder, quieter, mute, unmute, max. Not a slider shown in an app or on a page (that is a task)",
    "media": "Control music or video playback: play, pause, resume, next track, previous track, skip",
    "screenshot": "Take a screenshot of the screen",
    "open_folder": "Open a folder like Downloads, Desktop, Documents, or the home folder in Finder",
    "system": "System-level action: lock the screen, put the display to sleep, show the desktop, toggle dark mode, empty the trash",
    "task": "Showing where something is on screen ('wo ist der Teilen-Knopf?', 'where is the export button?', 'how do I change the line weight?'), or any action on something shown in the app in front (click, double-click or right-click an item, choose an option, tick a box, turn a switch on, drag a card, reorder a list, select a word, set a slider, pick a date, give a rating), or a multi-step task that needs looking at the screen and doing several things inside an app or website: fill in a form, find and click something specific, reply to a message, search a site and open a result, change a setting, compose and send an email (for example 'reply to the last email from Sam saying yes', 'find the cheapest flight to London on google flights', 'turn on dark mode in the settings app')",
    "stop": "Tell the assistant to stop listening, go to sleep, or exit",
    "none": "Not a command for the computer: conversation, thinking aloud, background chatter, or unintelligible",
}

SHORTCUT_CRITERIA: dict[str, str] = {
    "enter": "press enter / return / submit",
    "escape": "press escape / cancel / dismiss",
    "tab": "press the tab key",
    "space": "press the space bar",
    "backspace": "delete the previous character / backspace",
    "arrow_up": "press the up arrow",
    "arrow_down": "press the down arrow",
    "arrow_left": "press the left arrow",
    "arrow_right": "press the right arrow",
    "copy": "copy the selection",
    "paste": "paste from the clipboard",
    "cut": "cut the selection",
    "undo": "undo the last change",
    "redo": "redo",
    "select_all": "select all / select everything",
    "save": "save the file / document",
    "find": "open find / search within the page or document",
    "new": "create a new file, document, note, or message in the current app",
    "new_tab": "open a new browser tab",
    "close_tab_or_window": "close the current tab or window",
    "reopen_closed_tab": "reopen the last closed tab",
    "quit_app": "quit / exit the current application entirely",
    "minimize_window": "minimize the window",
    "hide_app": "hide the current app",
    "fullscreen": "toggle full screen",
    "next_tab": "switch to the next tab",
    "previous_tab": "switch to the previous tab",
    "browser_back": "back one page in the browser history",
    "browser_forward": "go forward",
    "reload": "reload / refresh the page",
    "address_bar": "focus the browser address bar / URL bar",
    "spotlight": "open Spotlight search, only when the user says Spotlight (apps are opened with open_app, never through Spotlight)",
    "switch_app": "switch to the previous / next application (command-tab)",
    "next_window": "switch to the next window of the current app",
    "delete_word": "delete the previous word",
    "delete_line": "delete the current line / everything before the cursor on this line",
    "zoom_in": "zoom in / make text bigger",
    "zoom_out": "zoom out / make text smaller",
    "bold": "make the selection bold",
    "italic": "make the selection italic",
    "send_message": "send the message (command-enter)",
    "emoji_picker": "open the emoji picker",
}

# regexes that peel the payload text off a spoken command
_TEXT_PATTERNS = [
    r"^(?:please\s+)?(?:can you\s+|could you\s+)?(?:type|write|enter|dictate|input|put|insert|say|send|text|paste)(?:\s+in|\s+out|\s+the\s+words?|\s+the\s+text|\s+this|\s+that)?[:,]?\s+(?P<t>.+)$",
    r"^(?:please\s+)?(?:can you\s+|could you\s+)?(?:search|google|look\s*up|find|look\s+for|show\s+me|pull\s+up)(?:\s+(?:on|in)\s+\w+(?:\s+\w+)?)?(?:\s+for)?[:,]?\s+(?P<t>.+)$",
    # German: "öffne Safari und such Wetter Zürich", "google nach Zügen nach Bern", "schreib Hallo Anna"
    r"\b(?:such(?:e|t)?|google|googel|finde?|zeig\s+mir|schau\s+nach)(?:\s+(?:auf|in|bei)\s+\w+)?(?:\s+nach)?[:,]?\s+(?P<t>.+)$",
    r"\b(?:schreib(?:e)?|tipp(?:e)?|gib\s+ein|trag\s+ein)[:,]?\s+(?P<t>.+)$",
    # French, Italian, Spanish, Portuguese: "cherche la météo à Lausanne", "cerca voli per Roma", "busca hoteles en Madrid",
    # "écris Bonjour Anna", "scrivi Ciao Marco", "escribe Hola Ana", "escreve Olá Ana"
    r"\b(?:cherche[rz]?|recherche[rz]?|trouve[rz]?|montre[\s-]moi|montrez[\s-]moi|cerca(?:re)?|trova(?:mi)?|mostrami|"
    r"busca(?:r)?|búscame|encuentra|muéstrame|enséñame|procura(?:r)?|pesquisa(?:r)?|pesquise|mostra-me|mostre-me)"
    r"(?:\s+(?:sur|dans|su|en|no|na|em)\s+\w+)?(?:\s+(?:pour|per|para))?[:,]?\s+(?P<t>.+)$",
    r"\b(?:écri[st]|écrire|écrivez|ecris|tape[rz]?|saisis|scrivi|digita|inserisci|escribe|escriba|escribir|teclea|"
    r"escreve|escreva|digite)[:,]?\s+(?P<t>.+)$",
    r"^.*?\b(?:for|about|of|on)\s+(?P<t>.+)$",
    r"[\"“'](?P<t>[^\"”']+)[\"”']",
]
_TITLE = re.compile(r"\b(?:called|titled|named|labeled|that says|saying|with the title)\s+(?P<t>.+)$", re.I)
_TRAILING_IN_APP = re.compile(r"\s+(?:in|into|inside|on|ins|sur|dans|su|nel|en|no|na|em)\s+(?:the\s+|das\s+|die\s+|den\s+|dem\s+)?(?:[A-Z][\w.]*|notes|chrome|cursor|safari|slack|mail|messages|terminal|finder)(?:\s+app)?\s*[.!?]?$")
# "blue running shoes in the search box", "12 into the quantity field": the field is where it goes, not what is typed
_TRAILING_FIELD = re.compile(
    r"\s+(?:in|into|inside|on|ins|im|in\s+(?:das|dem|die|den))\s+(?:the\s+|this\s+|that\s+)?(?:[\w'-]+\s+){0,3}?"
    r"(?:box|field|search\s*bar|address\s*bar|input|text\s*box|text\s*area|cell|column|feld|suchfeld|textfeld|zelle|spalte)\b.*$",
    re.I)
_TRAILING_SUBMIT = re.compile(
    r"[\s,.]*(?:and|then)?\s*(?:hit|press|and)\s+(?:enter|return|send|submit)\s*[.!]?$", re.I
)
# Where two steps may be joined. "then" always starts a new step; "and" only when a command verb follows it, so
# "add 2 and 2" and "search for salt and pepper" stay one step.
_SPLIT_COMPOUND = re.compile(r"\s*,?\s*\b(?P<sep>and\s+then|and\s+also|then|und\s+dann|und\s+auch|dann|and|und)\b\s*",
                             re.I)
_SEQ_WORDS = {"then", "and then", "dann", "und dann"}


def _clean(s: str) -> str:
    s = s.strip().strip('"“”\'')
    s = _TRAILING_SUBMIT.sub("", s).strip()
    return s.rstrip(" .").strip()


def text_candidates(utterance: str) -> dict[str, str]:
    """Candidate spans that might be the payload text. Spacedive picks; code never guesses."""
    cands: list[str] = []

    def add(t: str) -> None:
        t = _clean(t)
        if t and t not in cands:
            cands.append(t)

    m = _TITLE.search(utterance)
    if m:
        add(m.group("t"))
    for pat in _TEXT_PATTERNS:
        m = re.search(pat, utterance, flags=re.I)
        if m:
            add(m.group("t"))
            add(_TRAILING_FIELD.sub("", m.group("t")))
            add(_TRAILING_IN_APP.sub("", m.group("t")))
    whole = _clean(utterance)
    if whole and whole not in cands:
        cands.append(whole)
    if not cands:
        cands.append(utterance.strip() or "(nothing)")
    return {f"c{i}": c for i, c in enumerate(cands[:6])}


_DOMAIN = re.compile(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+)\b", re.I)
_SITE_WORD = re.compile(
    r"\b(?:go to|open|visit|pull up|bring up|load|navigate to|take me to)\s+(?:the\s+)?(?:website\s+|site\s+)?([a-z0-9][a-z0-9 .-]*?)(?:\s+(?:website|site|dot com|\.com|page|homepage))?\s*[.!?]?$",
    re.I,
)


# "ouvre youtube", "va sur le site galaxus", "apri il sito di repubblica", "abre amazon", "abra o site da globo"
_SITE_WORD_INTL = re.compile(
    r"\b(?:ouvre[zr]?|va\s+sur|aller\s+sur|apri(?:re)?|vai\s+su|vai\s+a|abre|abra|abrir|ve\s+a|vai\s+para|öffne|geh\s+auf)\s+"
    r"(?:(?:le|il|el|o|la|die|den)\s+)?(?:(?:site|sito|sitio|página|pagina|website|seite)\s+(?:web\s+)?(?:de\s+|di\s+|da\s+|do\s+|von\s+)?)?"
    r"([a-z0-9][a-z0-9 .-]*?)(?:\s+(?:point\s+com|punto\s+com|ponto\s+com|punkt\s+com|dot\s+com|\.com))?\s*[.!?]?$",
    re.I,
)


def domain_guess(utterance: str) -> str | None:
    m = _DOMAIN.search(utterance)
    if m:
        return m.group(1).lower()
    m = _SITE_WORD.search(utterance) or _SITE_WORD_INTL.search(utterance)
    if m:
        word = m.group(1).strip().lower().replace(" dot ", ".").replace(" ", "")
        if word and word not in ("it", "that", "this"):
            return word if "." in word else f"{word}.com"
    return None


@dataclass
class Plan:
    utterance: str
    action: str
    confidence: float
    args: dict[str, Any] = field(default_factory=dict)
    answers: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0

    def __str__(self) -> str:
        a = ", ".join(f"{k}={v!r}" for k, v in self.args.items())
        return f"{self.action}({a})  conf={self.confidence:.2f}  {self.latency_ms}ms"


class Brain:
    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = api_key or config.TYPESAFE_API_KEY
        if not self.api_key:
            from spacedive.brain import providers

            if not providers.no_model():
                raise SystemExit("TYPESAFE_API_KEY is not set (put it in .env)")
            # No model at all yet: start anyway. evaluate() answers every command with providers.no_model_line();
            # instant commands never reach it (spacedive/fast/instant.py).
        self.model = model or config.SPACEDIVE_MODEL
        from spacedive.brain import warm

        self.http = httpx.Client(
            timeout=15.0,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            http2=False,
            limits=warm.limits(),
        )
        if self.api_key:
            warm.register(self.http, lambda: config.TYPESAFE_URL)  # the router's host, warmed when listening starts
        # Keep the TCP+TLS connection warm so the first real command is fast.
        try:
            if not self.api_key:
                raise LookupError("no model: nothing to warm up")
            # Same host as the real requests (OpenRouter when TYPESAFE_URL points there), or the warm-up warms nothing.
            from urllib.parse import urlsplit

            u = urlsplit(config.TYPESAFE_URL)
            self.http.get(f"{u.scheme}://{u.netloc}/api/v1/models" if "openrouter" in u.netloc else f"{u.scheme}://{u.netloc}/v1/models")
        except Exception:
            pass

    # ------------------------------------------------------------ questions

    def _questions(self, cands: dict[str, str], apps: list[str]) -> dict[str, Any]:
        q: dict[str, Any] = {
            "action": {
                "type": "choice",
                "instructions": "The user is speaking a voice command to their Mac. `utterance` is the transcript. Which single kind of action are they asking the computer to perform right now?",
                "criteria": ACTIONS,
            },
            "addressed": {
                "type": "noul",
                "instructions": "Is `utterance` an instruction spoken to a voice assistant that controls this computer (open, type, search, scroll, press, play, close, and so on), rather than conversation with another person, a phone call, reading aloud, or thinking out loud?",
                "criteria": {"true": "A direct instruction for the computer to do something now", "false": "Not directed at the computer, or not an instruction"},
            },
            "recommend": {
                "type": "noul",
                "instructions": "Does the user want the assistant to pick, choose, or recommend one specific result for them (for example 'recommend me a car', 'which one should I get', 'find me the best deal', 'pick the cheapest')?",
                "criteria": {"true": "They want one result chosen or recommended", "false": "They only want to find, open, or see results"},
            },
            "message_seller": {
                "type": "noul",
                "instructions": "Does the user want the assistant to contact, message, DM, or reach out to the seller or poster of the result it finds (for example 'and message the seller', 'send them a dm', 'ask if it is available')?",
                "criteria": {"true": "They want a message sent to the seller", "false": "No message is requested"},
            },
            "compound": {
                "type": "noul",
                "instructions": "Does `utterance` ask for two or more separate actions to be performed one after another (for example 'open chrome and go to youtube')? A single action with several words is not compound.",
                "criteria": {"true": "Two or more distinct actions are requested", "false": "Exactly one action is requested"},
            },
            # Mid-sentence gate (QUESTIONS.complete).
            "complete": {
                "type": "noul",
                "instructions": (
                    "Has the user finished saying the command in `utterance`, so it can be executed now "
                    "without waiting for more words? Speech arrives word by word. A command is complete when "
                    "its verb and any required object are present (an app for open, a site for go to, a query "
                    "for search, text for type). Fragments like 'open the' or 'search for' are not complete."
                ),
                "criteria": {
                    "true": "Complete, actionable command (for example 'open Notes', 'go to wikipedia', 'scroll down')",
                    "false": "Cut off before the required object; more words are clearly coming (for example 'open the', 'search for', 'type')",
                },
            },
            "requires_generation": {
                "type": "noul",
                "instructions": (
                    "Does fulfilling this command need free-form prose that is not already a span in the utterance "
                    "and not a deterministic formula or spreadsheet value? Examples that need generation: summarize "
                    "three problems in sentences, draft slide body copy, write an email. Examples that do NOT: open "
                    "an app, type words the user already said, write =(B2-C2)/B2, click a button, highlight cells."
                ),
                "criteria": {
                    "true": "Needs generated prose (summary, slide sentences, original wording)",
                    "false": "Closed choice, known span, or deterministic formula/script is enough",
                },
            },
            "app": {
                "type": "choice",
                "instructions": "Assume the user wants to open or switch to an application. Which installed application in `apps` do they mean? Match on meaning: 'chrome' means Google Chrome, 'settings' means System Settings, 'browser' means the default browser. Choose `none` if no listed app matches.",
                "criteria": {**{a: None for a in apps}, "none": "No listed application matches what the user said"},
            },
            "site": {
                "type": "choice",
                "instructions": "Assume the user wants to open a website. Which site do they mean? Choose `other` if it is not one of the listed sites.",
                "criteria": {**{s: None for s in actions.SITES}, "other": "A site not in this list"},
            },
            "engine": {
                "type": "choice",
                "instructions": "Assume the user wants to search for something. Which site or search engine should the search run on? If the user does not name a site, choose google.",
                "criteria": {e: None for e in actions.SEARCH_ENGINES},
            },
            "text": {
                "type": "choice",
                "instructions": "Assume the user wants some text typed or searched. `candidates` holds possible payloads cut from the utterance. Which candidate is exactly the payload text the user intends, with no command words (like 'type', 'search for', 'on youtube') and no trailing 'and press enter' included?",
                "criteria": {k: v for k, v in cands.items()},
            },
            "in_app": {
                "type": "noul",
                "instructions": "Does the user name a specific application that the action should happen inside of (for example 'in the notes app', 'in chrome', 'in cursor')? Naming an app as the thing to open does not count unless the action is something done inside it.",
                "criteria": {"true": "An application is named as the place where the action happens", "false": "No application is named, or the app is only the thing being opened"},
            },
            "new_kind": {
                "type": "choice",
                "instructions": "Assume the user wants to create something new. What kind of thing?",
                "criteria": {"tab": "a new browser tab", "window": "a new window", "item": "a new note, document, file, message, email, page, or anything else created with the app's New command"},
            },
            "has_title": {
                "type": "noul",
                "instructions": "Assume the user is creating a new note, document, or file. Do they give it a title or initial text (for example 'called groceries', 'titled ideas', 'that says hello')?",
                "criteria": {"true": "A title or initial text is given", "false": "No title or text is given"},
            },
            "submit": {
                "type": "noul",
                "instructions": "After typing the text, does the user also want the enter/return key pressed (they say things like 'and hit enter', 'and send it', 'and search')?",
                "criteria": {"true": "The user explicitly asks to submit, send, or press enter afterwards", "false": "They only want the text typed"},
            },
            "shortcut": {
                "type": "choice",
                "instructions": "Assume the user wants a key or keyboard shortcut pressed. Which one?",
                "criteria": SHORTCUT_CRITERIA,
            },
            "scroll_dir": {
                "type": "choice",
                "instructions": "Assume the user wants to scroll. In which direction?",
                "criteria": {"down": "scroll down / further", "up": "scroll up / back up", "top": "jump to the very top", "bottom": "jump to the very bottom"},
            },
            "scroll_amount": {
                "type": "choice",
                "instructions": "Assume the user wants to scroll up or down. How far?",
                "criteria": {"little": "a little / a bit / a few lines", "page": "a normal amount, about one screen; the default when unspecified", "a_lot": "a lot / way down / far"},
            },
            "volume_op": {
                "type": "choice",
                "instructions": "Assume the user wants to change the volume. What change?",
                "criteria": {"up": "louder / turn it up", "down": "quieter / turn it down", "mute": "mute / silence", "unmute": "unmute / sound back on", "max": "maximum / all the way up", "half": "medium / half volume"},
            },
            "media_op": {
                "type": "choice",
                "instructions": "Assume the user wants to control playback. What?",
                "criteria": {"play_pause": "play, pause, resume, or stop the current track or video", "next": "next track / skip this song", "previous": "previous track / go back a song"},
            },
            "folder": {
                "type": "choice",
                "instructions": "Assume the user wants to open a folder in Finder. Which one?",
                "criteria": {f: None for f in actions.FOLDERS},
            },
            "system_op": {
                "type": "choice",
                "instructions": "Assume the user wants a system-level action. Which one?",
                "criteria": {"lock": "lock the screen", "sleep_display": "put the display / screen to sleep", "show_desktop": "show the desktop", "toggle_dark_mode": "switch between dark and light mode", "empty_trash": "empty the trash"},
            },
        }
        return q

    # ------------------------------------------------------------ inference

    def evaluate(self, utterance: str, front: str | None = None) -> Plan:
        from spacedive.brain import providers

        if providers.no_model():  # first run without any model: one plain line instead of an HTTP error
            return Plan(utterance, "no_model", 1.0)
        apps = actions.installed_apps()
        cands = text_candidates(utterance)
        state = {
            "utterance": utterance,
            "frontmost_app": front if front is not None else actions.frontmost_app(),
            "apps": apps,
            "candidates": cands,
        }
        payload = {"state": state, "model": self.model, "questions": self._questions(cands, apps)}
        t0 = time.perf_counter()
        from spacedive.brain import http_retry, llm

        url = llm.check_base(config.TYPESAFE_URL)  # the key never goes out over plain http to another machine
        r = http_retry.send(lambda: self.http.post(url, json=payload))  # one 502 no longer fails the whole command
        r.raise_for_status()
        data = r.json()
        ms = int((time.perf_counter() - t0) * 1000)
        from spacedive.brain import settle

        # Runs at once only what the words show (an app or site by name, a URL, volume …); the rest looks at the screen.
        return settle.settle(self._to_plan(utterance, data["answers"], cands, ms), front=state["frontmost_app"])

    def _to_plan(self, utterance: str, ans: dict[str, Any], cands: dict[str, str], ms: int) -> Plan:
        act = ans["action"]
        action = act["choice"]
        conf = float(act["confidence"])
        args: dict[str, Any] = {}

        def ch(key: str) -> tuple[str, float]:
            a = ans[key]
            return a["choice"], float(a["confidence"])

        if action == "open_app":
            app, c = ch("app")
            args["app"] = app
            conf = min(conf, c)
            if app == "none":  # "open LinkedIn": not an app on this Mac, but a website it knows
                site = site_in(utterance)
                if site:
                    action, args = "open_website", {"url": actions.SITES[site], "site": site}
                else:  # "go to my connections": no app, no site: something on the screen in front, so look at it
                    action, args = "task", {"compound": False, "screen_only": True}
                    conf = max(conf, config.ACTION_MIN_CONFIDENCE)
        elif action == "open_website":
            site, c = ch("site")
            if site != "other":
                args["url"] = actions.SITES[site]
                args["site"] = site
                conf = min(conf, c)
            else:
                dom = domain_guess(utterance)
                if dom:
                    args["url"] = f"https://{dom}"
                    args["site"] = dom
                else:  # nothing to navigate to: fall back to a search
                    action = "web_search"
        if action == "web_search":
            engine, c1 = ch("engine")
            tkey, c2 = ch("text")
            args["engine"] = engine
            args["query"] = cands.get(tkey, utterance)
            conf = min(conf, c2)
        elif action == "type_text":
            tkey, c = ch("text")
            args["text"] = cands.get(tkey, utterance)
            args["submit"] = float(ans["submit"]["noul"]) > config.YES
            conf = min(conf, c)
        elif action == "new_item":
            args["kind"], _ = ch("new_kind")
            if float(ans["has_title"]["noul"]) > config.YES:
                tkey, _ = ch("text")
                args["title"] = cands.get(tkey, "")
        elif action == "shortcut":
            s, c = ch("shortcut")
            args["shortcut"] = s
            conf = min(conf, c)
        elif action == "scroll":
            d, c = ch("scroll_dir")
            a, _ = ch("scroll_amount")
            args["direction"], args["amount"] = d, a
            conf = min(conf, c)
        elif action == "volume":
            op, c = ch("volume_op")
            args["op"] = op
            conf = min(conf, c)
        elif action == "media":
            op, c = ch("media_op")
            args["op"] = op
            conf = min(conf, c)
        elif action == "open_folder":
            f, c = ch("folder")
            args["folder"] = f
            conf = min(conf, c)
        elif action == "system":
            op, c = ch("system_op")
            args["op"] = op
            conf = min(conf, c)

        # "in the notes app": focus that app before acting inside it
        if action in ("new_item", "shortcut", "type_text", "scroll") and float(ans["in_app"]["noul"]) > config.YES:
            app, _ = ch("app")
            if app != "none":
                args["in_app"] = app
        args["compound"] = float(ans["compound"]["noul"]) > config.YES or looks_compound(utterance)
        args["recommend"] = float(ans["recommend"]["noul"]) > config.YES
        args["message_seller"] = float(ans["message_seller"]["noul"]) > config.YES
        args["addressed"] = round(float(ans["addressed"]["noul"]), 2)
        if "requires_generation" in ans:
            args["requires_generation"] = float(ans["requires_generation"]["noul"]) > config.YES
        else:
            args["requires_generation"] = False
        return Plan(utterance, action, conf, args, ans, ms)


_SUBMIT_ONLY = re.compile(r"^(?:then\s+)?(?:hit|press|and)?\s*(?:enter|return|send|submit)(?:\s+it)?$", re.I)


_STEP_VERB = re.compile(
    r"^(?:please\s+|bitte\s+)?(?:search|look\s+up|find|type|write|click|double[- ]click|right[- ]click|press|hit|open|"
    r"go|navigate|visit|send|play|pause|scroll|reply|forward|create|make|add|show|close|quit|select|copy|paste|save|"
    r"sort|fill|enter|submit|start|launch|switch|turn|set|mute|unmute|move|drag|delete|remove|rename|share|download|"
    r"upload|take|tell|read|check|compose|draft|translate|summarize|summarise|zoom|minimize|maximize|insert|change|"
    r"tap|choose|pick|put|bookmark|archive|reload|refresh|undo|redo|"
    r"such|suche|öffne|öffnen|schreib|schreibe|klick|klicke|geh|gehe|tipp|tippe|drück|drücke|schick|schicke|"
    r"sende|spiel|spiele|mach|mache|erstell|erstelle|zeig|zeige|schließ|schließe|kopier|kopiere|füg|füge|"
    r"speicher|speichere|lösch|lösche|scroll|scrolle|starte|wähl|wähle|antworte|leg|lege)\b", re.I)


def looks_compound(utterance: str) -> bool:
    """Two steps joined by "and"/"then", each starting with a verb ("go to LinkedIn and search for Spacedive")."""
    parts = split_compound(utterance)
    return len(parts) > 1 and sum(bool(_STEP_VERB.match(p)) for p in parts) >= 2


def site_in(utterance: str) -> str | None:
    """A known website named in the words ("open LinkedIn" -> linkedin), longest name first."""
    low = re.sub(r"[^a-z0-9 ]+", " ", utterance.lower())
    squashed = low.replace(" ", "")
    for site in sorted(actions.SITES, key=len, reverse=True):
        name = site.replace("_", "")
        if site != "other" and (re.search(rf"\b{re.escape(site.replace('_', ' '))}\b", low) or (len(name) > 4 and name in squashed)):
            return site
    return None


def _step_parts(utterance: str) -> list[str]:
    """Cut only where a new command clearly starts: after "then", or after "and" when a command verb follows.
    Every other "and" stays inside its step, with every word kept ("open Calculator and add 2 and 2" ->
    ["open Calculator", "add 2 and 2"])."""
    parts: list[str] = []
    start = 0
    for m in _SPLIT_COMPOUND.finditer(utterance):
        head, rest = utterance[start:m.start()], utterance[m.end():]
        if not head.strip(" ,.") or not rest.strip(" ,.!?"):
            continue
        sep = re.sub(r"\s+", " ", m.group("sep").lower())
        if (sep in _SEQ_WORDS and not re.match(r"\s*[\d.,+*/=-]", rest)) or _STEP_VERB.match(rest):
            parts.append(head)
            start = m.end()
    parts.append(utterance[start:])
    return [p.strip(" ,.") for p in parts if p.strip(" ,.")] or [utterance]


def split_compound(utterance: str) -> list[str]:
    """Split 'A and then B' into parts, only where a new command starts (`_step_parts`). A trailing 'hit enter'
    is not its own step: the type_text plan already carries submit=True."""
    parts = _step_parts(utterance)
    if len(parts) > 1 and _SUBMIT_ONLY.match(parts[-1]):
        parts = parts[:-1]
        if len(parts) == 1:
            return [utterance]
        parts[-1] = parts[-1] + " and hit enter"
    return parts
