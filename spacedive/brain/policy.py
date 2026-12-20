"""Spacedive chooses an operation and its target; a small OpenAI-compatible model writes field values.

Desktop decision cycle. One TypeSafe request per decision cycle carries:

* ``operation``      Choice over the operations that are actually possible on this screen.
* ``click_target``   Choice over the observed clickable elements (speculative).
* ``type_text_target`` Choice over the observed editable fields (speculative).
* ``open_app_target`` Choice over installed applications (speculative).
* ``press_key_target`` Choice over a small closed key set (speculative).
* ``text_value``     Only without a text model: Choice over spans cut from the goal by code,
                     so the typed value is *selected*, never generated.

The executor consumes only the head that matches the chosen operation.
"""
from __future__ import annotations

from spacedive.brain import untrusted
import json
import math
import os
import re
import time
from typing import Any

import httpx

from spacedive import config, local
from spacedive.modes.questions import APP_TARGET, KEY_TARGET, NEXT_ACTION, TARGET, TEXT_SELECT, TEXT_VALUE

CLIENT = httpx.Client(http2=False, timeout=25, limits=httpx.Limits(keepalive_expiry=30.0))  # spacedive/brain/warm.py

OPERATIONS = {"click": "CLICK", "fill": "TYPE_TEXT", "open_app": "OPEN_APP", "key": "PRESS_KEY"}
LABELS = {
    "CLICK": "Click a visible button, link, checkbox, radio, tab, menu item, row, or field on the current screen.",
    "TYPE_TEXT": "Enter text into a visible editable field, or set a slider to a number. The value is supplied separately from the goal.",
    "OPEN_APP": "Open or switch to a different installed application; the screen then shows that app.",
    "PRESS_KEY": "Press one key: enter, escape, tab, arrows, backspace, or command-enter.",
}
DRAG = "DRAG"
DRAG_LABEL = ("Press and hold one visible item and drop it onto another: move a calendar event to another day, a clip "
              "in a timeline, a file into a folder or app, a card to another list. `drag_source` and `drag_target` say which.")
DRAG_SOURCE_RULES = """Assume the next operation is DRAG. Which observed element must be picked up (pressed and held) to
advance the goal: the event, clip, file, card or row the user wants moved? Choose only an offered index."""
DRAG_TARGET_RULES = """Assume the next operation is DRAG. On which observed element must it be dropped: the folder, app,
list, day column header (for a calendar move to another day: the header of that day), or the item it should land
before? Never the item being moved. Choose only an offered index."""
LOOK = "LOOK_AND_CLICK"
LOOK_LABEL = ("Click something that is visible on the screen but missing from `elements` (a drawing canvas, game, "
              "chart, icon-only toolbar, or web canvas); it is found by looking at a screenshot.")

# Batched follow-ups: after typing, the next key (and one more field of the same form) can run
# without another model round trip. Each follow-up is re-checked against a fresh observation.
BATCH_MIN = float(os.environ.get("AUTODO_BATCH_MIN", "0.8"))
BATCH_KEYS = ("enter", "tab", "send_message", "arrow_down", "escape")
THEN_KEY_RULES = """Assume the next operation types text into a field. Which key, if any, must be pressed right after that
typing, so the goal advances, with no need to look at the screen in between? enter submits a search box, address bar,
chat input or single-field form; send_message sends a composed message. Choose none when the user should look at the
screen first (suggestions to pick, more fields to fill, a review step) or when no key is needed."""
THEN_FIELD_RULES = """Assume the next operation types text into one field of a form. Which OTHER visible field, if any, must
be filled right after it with a value the goal states (for example the password after the user name, the subject after the
recipient)? Choose none if no other field needs a value from the goal."""
THEN_VALUE_RULES = """Assume a second field of the same form is filled right after the first. `candidates` holds spans cut from the
goal by code. Which candidate is exactly the text for that second field?"""


COMPOSE = "compose"
COMPOSE_LABEL = ("None of the spans: the text must be read from the screen (copied, a number, an address, a list of "
                 "items shown) or written from it; the text model composes it")


MENU = "MENU"
MENU_LABEL = ("Run a command from the app's menu bar (File, Edit, View, Format, Message …), listed in `menu_target` with "
              "its keyboard shortcut. Works without opening the menu; often the only way to New Folder, Sort, Export, Rename.")
MENU_RULES = """Choose the menu command to run if the next operation is MENU: the one whose name does the next step of the
goal (for example File › New Folder to make a folder, Message › Reply to answer an email, Table › Sort Descending).
Choose only an offered item."""
CLICK_KINDS = {"single": "A normal click: press a button, select a row, focus a field, open a link.",
               "double": "A double-click: open a file, folder, song or document from a list; start editing a cell or name.",
               "right": "A right-click: open the item's context menu, for actions on it (rename, move to, delete, reply, "
                        "add to playlist, pin, react) that no visible button offers."}
CLICK_KIND_RULES = """Assume the next operation is CLICK on the chosen target. Which kind of click advances the goal?
Prefer single unless opening an item from a list or changing the value shown in a table cell needs a double-click,
or the action on that item is only in its context menu (right)."""


def click_kinds_enabled() -> bool:
    return (os.environ.get("SPACEDIVE_CLICK_KINDS") or "on").lower() not in ("0", "off", "no", "false")


def _confident_kind(answer: Any) -> str:
    """double / right only when that head is valid and sure; anything else is a plain click (never an error)."""
    try:
        a = validate_choice(answer, CLICK_KINDS)
    except ValueError:
        return "single"
    return a["choice"] if a["choice"] != "single" and a["probabilities"][a["choice"]] >= 0.55 else "single"


CHROME_PLACE = "browser toolbar, not the web page"
# Goals that really mean the browser's own address bar: a URL, a site, a web search, a new tab.
_WEB_NAV = re.compile(r"\b(?:url|address\s*bar|adressleiste|location\s*bar|links?|website|web\s*site|web\s*page|webseite|"
                      r"homepage|domain|google|bing|duckduckgo|ecosia|search\s+the\s+web|im\s+web|online|new\s+tab|neue[rn]?\s+tab)\b"
                      r"|\b[\w-]+\.(?:com|org|net|io|ch|de|fr|it|co|uk|app|dev|ai|gov|edu)\b", re.I)
_GO_TO = re.compile(r"\b(?:go\s+to|open|visit|navigate\s+to|geh\s+(?:auf|zu)|öffne)\s+(?:the\s+|die\s+|den\s+)?([\w-]{3,})", re.I)


def page_first(actions: list[dict[str, Any]], goal: str, state: dict[str, Any]) -> list[dict[str, Any]]:
    """In a browser showing a page, the toolbar's fields (address bar, "smart search field") are not offered for a
    goal about the page: one that names a field ("in the search box"), edits a value ("change … to 12"), names a
    shortcut, or when the page itself has a field. They stay for a URL, a site, a web search, or a place to go
    that this page does not show."""
    chrome = {a.get("node") for a in actions if a.get("kind") == "fill" and a.get("chrome")}
    if not chrome:
        return actions
    if _WEB_NAV.search(goal or ""):
        return actions
    from spacedive.act import named_keys
    from spacedive.act.typing import REPLACE_WORDS
    from spacedive.brain import guard

    if not (guard.names_field(goal) or REPLACE_WORDS.search(goal or "") or named_keys.find(goal or "")):
        seen = (str(state.get("text") or "") + " " + " ".join(str(a.get("label") or "") for a in actions)).lower()
        go = _GO_TO.search(goal or "")
        if go and go.group(1).lower() not in seen:
            return actions  # a place this page does not show: the address bar may be the way there
        if not any(a.get("kind") == "fill" and not a.get("chrome") for a in actions):
            return actions  # the page has no field of its own
    return [a for a in actions if not (a.get("chrome") and a.get("node") in chrome)]


def compose_available() -> bool:
    """A text model can write a field value from the screen (TEXT_MODEL_API_KEY, else the OpenRouter key). Never in local mode."""
    if local.enabled() or (os.environ.get("SPACEDIVE_COMPOSE") or "on").lower() in ("0", "off", "no", "false"):
        return False
    from spacedive.brain import providers

    return bool(os.environ.get("TEXT_MODEL_API_KEY") or os.environ.get("OPENROUTER_API_KEY") or providers.active())


def batch_enabled() -> bool:
    return (os.environ.get("AUTODO_BATCH") or "off").strip().lower() not in ("0", "off", "false", "no")


def post_json(url: str, key: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
    from spacedive.brain import http_retry, llm

    llm.check_base(url)  # https, or a server on this Mac: the key never goes out in clear
    try:  # a refused connection or a 429/5xx hiccup is tried again (Retry-After honoured, at most 4 s); never a timeout
        response = http_retry.send(lambda: CLIENT.post(url, json=body, headers={"Authorization": f"Bearer {key}", **(headers or {})}))
    except httpx.HTTPError as e:
        from spacedive.brain.blip import ModelConnectionError

        raise ModelConnectionError("Model connection failed; no action executed.",
                                   timeout=isinstance(e, httpx.TimeoutException)) from None
    if response.is_error:  # keeps the response, so the plain line can read the provider's own reason and wait time
        raise ModelHTTPError(f"Model provider returned HTTP {response.status_code}; no action executed.",
                             request=response.request, response=response)
    return response.json()


class ModelHTTPError(httpx.HTTPStatusError, RuntimeError):
    """The model service answered with an error status. A RuntimeError for old callers; carries the response."""


def validate_choice(answer: Any, ids: Any) -> dict[str, Any]:
    try:
        probabilities = answer["probabilities"]
        numbers = [*probabilities.values(), answer["confidence"]]
        valid = (
            answer["choice"] in ids
            and set(probabilities) == set(ids)
            and all(type(n) in (int, float) and math.isfinite(n) and 0 <= n <= 1 for n in numbers)
            and abs(sum(probabilities.values()) - 1) < 0.02
            and probabilities[answer["choice"]] >= max(probabilities.values()) - 1e-6
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        if local.enabled():
            raise local.LocalDecisionError("The local model gave no valid choice; stopped, nothing was clicked.")
        raise ValueError("Invalid TypeSafe response; no action executed.")
    return answer


def action_space(actions: list[dict[str, Any]]) -> tuple[list[dict], dict[str, dict[str, dict]], dict[str, dict]]:
    """One index per observed element; each operation has its own valid target choices.

    Screen elements (click / fill) share one index per AX node. Apps and keys are targets too,
    keyed by their own names, so the model can only ever pick something the executor offered.
    """
    elements: list[dict[str, Any]] = []
    indices: dict[int, str] = {}
    targets: dict[str, dict[str, dict]] = {}
    controls: dict[str, dict] = {}
    for action in actions:
        kind = action["kind"]
        if kind not in OPERATIONS:
            controls[action["id"].upper()] = action
            continue
        operation = OPERATIONS[kind]
        group = targets.setdefault(operation, {})
        if kind == "open_app":
            group[action["app"]] = action
            continue
        if kind == "key":
            group[action["key"]] = action
            continue
        node = action["node"]
        if node not in indices:
            index = str(len(elements) + 1)
            indices[node] = index
            element = {k: action[k] for k in ("role", "subrole", "value", "checked", "selected", "expanded",
                                              "area", "appeared", "offscreen") if k in action}
            if action.get("chrome"):
                element["place"] = CHROME_PLACE
            element.update(index=index, label=action["label"].removeprefix("Focus "), operations=[])
            elements.append(element)
        index = indices[node]
        element = elements[int(index) - 1]
        if operation not in element["operations"]:
            element["operations"].append(operation)
        group[index] = action
    return elements, targets, controls


_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_NUMBER = re.compile(r"[$€£]?\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:k|K|CAD|USD|EUR))?")
_LABELLED = re.compile(
    r"\b(?:postal\s*code|postcode|zip(?:\s*code)?|email|e-mail|username|user\s*name|password|phone|search\s+(?:term|query)|query|keyword|address|name)"
    r"\s*(?:is|:|=|of)?\s*(?P<v>[A-Za-z0-9@._+-]+(?:\s+[A-Za-z0-9@._+-]+){0,3}?)(?=[,.;]|\s+(?:and|then|in|on|for|to)\b|$)",
    re.I,
)
_RECIPIENT = re.compile(
    r"\b(?:write|send|address|email|mail|forward|schreib|schreibe|sende|schick|schicke|adressier)\s+(?:it|this|that|the\s+\w+|es|das|ihn|sie|die\s+\w+)?\s*"
    r"(?:to|an)\s+(?P<v>[A-ZÄÖÜ][\w.@+-]*(?:\s+[A-ZÄÖÜ][\w.@+-]*)?|[\w.+-]+@[\w.-]+)")
_SUBJECT = re.compile(
    r"\b(?:subject|betreff|title|titel)(?:\s+line)?\s*(?:to|is|as|=|:|auf|zu|ist|lautet)?\s*[\"“«']?(?P<v>[^\"”»'.,;\n]+?)[\"”»']?(?=[.,;\n]|$)",
    re.I)
_LEAD_VERB = re.compile(
    r"^(?:please\s+)?(?:find|search(?:\s+for)?|look(?:\s+up|\s+for)?|google|show(?:\s+me)?|get(?:\s+me)?|pull\s+up|open|go\s+to)\s+(?:me\s+)?",
    re.I,
)


def text_candidates(goal: str) -> dict[str, str]:
    """Spans cut from the goal by code. Spacedive selects one; nothing is generated.

    Besides the single-command cuts (quoted text, 'type X', 'search for X'), every sentence of a
    multi-sentence goal is a candidate, with and without its leading verb, so a paragraph goal
    still yields a usable query such as 'a used 2020 CLA for sale in Ontario under $15,000'."""
    from spacedive.brain.brain import text_candidates as cut

    spans: list[str] = list(cut(goal).values())

    def add(span: str) -> None:
        span = span.strip(" .,;:")
        if len(span) >= 2 and span not in spans:
            spans.append(span)

    # Labelled values: "postal code M5V 3L9", "zip 94107", "email x@y.z", "username kev", "search term ..."
    for m in _LABELLED.finditer(goal):
        add(m.group("v"))
    # Corrections and mail fields: "send it to Mia", "schreib es an Anna", "make the subject Launch notes", "Betreff Treffen".
    for m in _RECIPIENT.finditer(goal):
        add(m.group("v"))
    for m in _SUBJECT.finditer(goal):
        add(m.group("v"))
    # A date the goal names, written the ways date fields take it: "the 24th", "December 24" → 2026-12-24, 12/24/2026 …
    for v in date_values(goal):
        add(v)
    # Each clause of "open the palette with command K and go to Settings", without its verb: "Settings".
    from spacedive.brain.brain import split_compound

    clauses = split_compound(goal)
    if len(clauses) > 1:
        for clause in clauses:
            add(_LEAD_VERB.sub("", clause))
    # Amounts, years and numbers, as written and as plain digits: "$15,000 CAD" → "$15,000", "15,000", "15000".
    for m in _NUMBER.finditer(goal):
        raw = m.group(0)
        add(raw)
        digits = re.sub(r"[^\d.]", "", raw).rstrip(".")
        if digits:
            add(digits)
            if "," in raw:
                add(raw.replace("$", "").strip())
    for sentence in _SENTENCE.split(goal.strip()):
        sentence = sentence.strip(" .")
        if len(sentence) < 3:
            continue
        add(sentence)
        add(_LEAD_VERB.sub("", sentence))
        # Comma clauses of a long sentence are often the individual field values.
        if "," in sentence:
            for clause in sentence.split(","):
                add(_LEAD_VERB.sub("", clause))
    return {f"c{i}": span for i, span in enumerate(spans[:18])}


_DAY_ONLY = re.compile(r"\b(?:the\s+|den\s+|am\s+)?(\d{1,2})(?:st|nd|rd|th|\.)(?!\d)", re.I)
_DATE_GOAL = re.compile(r"\b(?:date|day|deliver\w*|due|on\s+the|datum|tag|liefer\w*|termin|calendar|kalender)\b|\b\d{1,2}(?:st|nd|rd|th)\b", re.I)


def date_values(goal: str, today: Any = None) -> list[str]:
    """The day a goal names, in the formats date fields take (ISO first). [] when no date is named.
    "the 24th" alone is this month's 24th (next month's when that has passed)."""
    import datetime as dt

    from spacedive.act import drag as _drag

    if not _DATE_GOAL.search(goal or ""):
        return []
    today = today or _drag._today()
    when = _drag.parse_when(goal, today)
    day = when.date if when is not None else None
    if day is None:
        m = _DAY_ONLY.search(goal)
        if not m:
            return []
        n = int(m.group(1))
        y, mo = today.year, today.month
        for _ in range(2):
            try:
                cand = dt.date(y, mo, n)
            except ValueError:
                cand = None
            if cand is not None and cand >= today:
                day = cand
                break
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        if day is None:
            return []
    return [day.isoformat(), f"{day.month:02d}/{day.day:02d}/{day.year}", f"{day.day:02d}.{day.month:02d}.{day.year}",
            f"{day:%B} {day.day}, {day.year}"]


CHOICES_MAX = 255


def drag_space(state: dict[str, Any], elements: list[dict[str, Any]], targets: dict[str, dict[str, dict]],
               ops: tuple[str, ...] = (DRAG,)) -> dict[str, dict]:
    """Indices the pointer can act on by position: the observed controls (same index) plus labelled plain nodes
    (text, pictures, groups), appended to `elements` with the operations in `ops` (DRAG and/or pointer gestures).
    Returns index → element action (with node and rect)."""
    by_node: dict[Any, str] = {}
    out: dict[str, dict] = {}
    for op in ("CLICK", "TYPE_TEXT"):
        for index, a in targets.get(op, {}).items():
            if a.get("node") is not None and a.get("rect") and index not in out:
                out[index] = a
                by_node[a["node"]] = index
    for index in out:
        el = elements[int(index) - 1]
        for op in ops:
            if op not in el["operations"]:
                el["operations"].append(op)
    for a in state.get("drag_nodes") or []:
        if len(out) >= CHOICES_MAX:
            break  # the model service takes at most 255 choices per question (a big page answered HTTP 422: nothing ran)
        if a.get("node") in by_node or not a.get("rect"):
            continue
        index = str(len(elements) + 1)
        elements.append({"index": index, "role": a.get("role", ""), "label": a["label"], "operations": list(ops)})
        by_node[a["node"]] = index
        out[index] = a
    return out


def _is_element(action: dict[str, Any]) -> bool:
    return action.get("kind") not in ("open_app", "key") and action.get("kind") in OPERATIONS


def _rejected(action: dict[str, Any], rejected: set[str]) -> bool:
    """An on-screen element the user turned down ("no, not that one"), by its element id, node or label."""
    if not _is_element(action):
        return False  # apps and keys are never excluded this way
    names = {str(action.get(k)) for k in ("id", "node", "label") if action.get(k) not in (None, "")}
    return bool(names & rejected)


def which_one(rejected: set[str]) -> dict[str, Any]:
    """No model call: every candidate on screen was turned down, so the step is to ask which one is meant."""
    from spacedive import lang

    shown = ", ".join(sorted(r for r in rejected if not r.isdigit())[:3])
    return {"choice": "BLOCKED", "operation": "BLOCKED", "target": None, "confidence": 1.0,
            "probabilities": {"BLOCKED": 1.0}, "operation_probabilities": {"BLOCKED": 1.0}, "target_probabilities": {},
            "target_confidence": None, "selected_text": None, "batch": [], "drag": None, "pointer": None,
            "click_kind": "single", "text_asked": False, "menu": None, "raw_answers": {}, "model": None, "usage": {},
            "latency_ms": 0, "request": {},
            "say": lang.t("Welches meinst du? Nicht {x}.", "Which one do you mean? Not {x}.", x=shown) if shown
            else lang.t("Welches meinst du?", "Which one do you mean?")}


def choose(state: dict[str, Any], goal: str, history: list[dict[str, Any]], *, text_model: bool | None = None,
           vision: bool | None = None, batch: bool | None = None, pointer: bool | None = None) -> dict[str, Any]:
    from spacedive.act import drag as _drag
    from spacedive.brain import vision as _vision

    avoid = set(state.get("avoid") or ())  # actions that just did nothing: not offered again on this screen
    acts = [a for a in state["actions"] if f"{a['kind']}:{a.get('label')}" not in avoid] if avoid else state["actions"]
    rejected = {str(r) for r in state.get("rejected") or () if r}  # "no, not that one": never picked again
    if rejected:
        kept = [a for a in acts if not _rejected(a, rejected)]
        if any(_is_element(a) for a in acts) and not any(_is_element(a) for a in kept):
            return which_one(rejected)  # every candidate was turned down: ask instead of guessing
        acts = kept
    acts = page_first(acts, goal, state)
    elements, targets, controls = action_space(acts)
    operations = {key: LABELS[key] for key in targets}
    operations.update({key: value["label"] for key, value in controls.items()})
    if vision is None:
        from spacedive.brain import multimodal as _mm

        vision = _vision.offered(len(targets.get("CLICK", {}))) or (bool(avoid) and _mm.fallback_mode() != "off")
    if vision:
        operations[LOOK] = LOOK_LABEL
    from spacedive.act import pointer as _pointer

    gestures = [op for op in _pointer.wanted(goal, history) if pointer is not False]
    space_ops = tuple(([DRAG] if _drag.wanted(goal) else []) + gestures)
    space = drag_space(state, elements, targets, space_ops) if space_ops else {}
    draggable = space if _drag.wanted(goal) and len(space) >= 2 else {}
    if draggable:
        operations[DRAG] = DRAG_LABEL
    pointable = space if gestures and space else {}
    for op in gestures if pointable else []:
        operations[op] = _pointer.LABELS[op]
    from spacedive.see import menus as _menus

    menu_items = {it["id"]: it for it in _menus.rank(goal, state.get("menu") or [])}
    if menu_items:  # the best matches named here too, so the operation choice knows the menu has the command
        operations[MENU] = MENU_LABEL + " Best matches here: " + "; ".join(_menus.label(it) for it in list(menu_items.values())[:4]) + "."
    operations.update(DONE="Every requirement is visibly satisfied.", BLOCKED="No supported operation can progress.")
    questions: dict[str, Any] = {
        "operation": {"type": "choice", "criteria": operations, "instructions": {"goal": goal, "rules": NEXT_ACTION}}
    }
    if menu_items:
        questions["menu_target"] = {"type": "choice", "criteria": {i: _menus.label(it) for i, it in menu_items.items()},
                                    "instructions": {"goal": goal, "rules": [NEXT_ACTION, MENU_RULES]}}
    if "CLICK" in targets and click_kinds_enabled():
        questions["click_kind"] = {"type": "choice", "criteria": dict(CLICK_KINDS), "instructions": {"goal": goal, "rules": CLICK_KIND_RULES}}
    for operation, candidates in targets.items():
        if operation == "OPEN_APP":
            questions["open_app_target"] = {
                "type": "choice",
                "criteria": {name: None for name in candidates},
                "instructions": {"goal": goal, "operation": operation, "rules": [NEXT_ACTION, APP_TARGET]},
            }
        elif operation == "PRESS_KEY":
            questions["press_key_target"] = {
                "type": "choice",
                "criteria": {key: a["label"] for key, a in candidates.items()},
                "instructions": {"goal": goal, "operation": operation, "rules": [NEXT_ACTION, KEY_TARGET]},
            }
        else:
            questions[operation.lower() + "_target"] = {
                "type": "choice",
                "criteria": {
                    index: {
                        "element": f"[{index}] {a['label']}",
                        "current_value": a.get("value", ""),
                        **{k: a[k] for k in ("role", "checked", "selected", "expanded") if k in a},
                        **({"place": CHROME_PLACE} if a.get("chrome") else {}),
                    }
                    for index, a in candidates.items()
                },
                "instructions": {"goal": goal, "operation": operation, "rules": [NEXT_ACTION, TARGET]},
            }
    if draggable:
        crit = {i: {"element": f"[{i}] {a['label'][:80]}", "role": a.get("role", "")} for i, a in draggable.items()}
        questions["drag_source"] = {"type": "choice", "criteria": crit, "instructions": {"goal": goal, "rules": [NEXT_ACTION, DRAG_SOURCE_RULES]}}
        hint = drag_hint(goal, draggable)
        questions["drag_target"] = {"type": "choice", "criteria": dict(crit),
                                    "instructions": {"goal": goal, "rules": [NEXT_ACTION, DRAG_TARGET_RULES], **hint}}
    if pointable:
        questions["pointer_target"] = {
            "type": "choice",
            "criteria": {i: {"element": f"[{i}] {a['label'][:80]}", "role": a.get("role", "")} for i, a in pointable.items()},
            "instructions": {"goal": goal, "rules": [NEXT_ACTION, _pointer.POINTER_TARGET_RULES]},
        }
    use_llm = bool(os.environ.get("TEXT_MODEL_API_KEY")) if text_model is None else text_model
    if local.enabled():
        use_llm = False  # local mode: typed text is a span cut from the goal, chosen by the model, never generated
    candidates: dict[str, str] = {}
    if "TYPE_TEXT" in targets and not use_llm:
        candidates = text_candidates(goal)
        criteria: dict[str, Any] = dict(candidates)
        if compose_available():
            criteria[COMPOSE] = COMPOSE_LABEL
        questions["text_value"] = {"type": "choice", "criteria": criteria, "instructions": TEXT_SELECT}
    if batch is None:
        batch = batch_enabled()
    if batch and "TYPE_TEXT" in targets:
        keys = {k: a["label"] for k, a in targets.get("PRESS_KEY", {}).items() if k in BATCH_KEYS}
        if keys:
            questions["then_key"] = {"type": "choice", "criteria": {"none": "No key right after typing", **keys},
                                     "instructions": {"goal": goal, "rules": THEN_KEY_RULES}}
        if candidates and len(targets["TYPE_TEXT"]) > 1:
            questions["then_field"] = {
                "type": "choice",
                "criteria": {"none": "No other field needs a value from the goal",
                             **{i: {"element": f"[{i}] {a['label']}", "current_value": a.get("value", "")} for i, a in targets["TYPE_TEXT"].items()}},
                "instructions": {"goal": goal, "rules": THEN_FIELD_RULES},
            }
            questions["then_value"] = {"type": "choice", "criteria": dict(candidates), "instructions": THEN_VALUE_RULES}
    body = {
        "model": os.environ.get("TYPESAFE_MODEL", config.SPACEDIVE_MODEL),
        "state": {
            "screen": {"about": untrusted.NOTE, "app": state["app"], "window": untrusted.clean(state["title"]), "text": untrusted.clean(state["text"]),
                       **({"open_dialog": state["dialog"]} if state.get("dialog") else {}),
                       **({"just_opened": state["popup"]} if state.get("popup") else {})},
            "elements": elements,
            **({"seen_in_other_apps": state["memory"]} if state.get("memory") else {}),
            **({"did_nothing_last_time": sorted(avoid)} if avoid else {}),
            **({"user_said_not_these": sorted(rejected)} if rejected else {}),
            **({"feedback": list(state["feedback"])[-6:]} if state.get("feedback") else {}),
            "recent_actions": [
                {k: h.get(k) for k in ("action", "kind", "text", "screen_changed")} for h in history[-10:]
            ],
            **({"candidates": candidates} if candidates else {}),
        },
        "questions": questions,
    }
    started = time.perf_counter()
    key = os.environ.get("TYPESAFE_API_KEY") or config.TYPESAFE_API_KEY
    if not key:
        raise RuntimeError("TYPESAFE_API_KEY is not set (put it in .env)")
    result = post_json(config.TYPESAFE_URL, key, body)
    answers = result["answers"]
    operation_answer = validate_choice(answers.get("operation", {}), operations)
    operation = operation_answer["choice"]
    target = None
    target_answer = None
    probabilities: dict[str, float] = {}
    if operation in targets:
        # Unused target heads cannot cause an action. Validate only the head the operation selected.
        head = operation.lower() + "_target"
        target_answer = validate_choice(answers.get(head, {}), targets[operation])
        target = target_answer["choice"]
        choice = targets[operation][target]["id"]
        probabilities = {a["id"]: target_answer["probabilities"][index] for index, a in targets[operation].items()}
    elif operation == DRAG:
        source_answer = validate_choice(answers.get("drag_source", {}), draggable)
        target_answer = validate_choice(answers.get("drag_target", {}), draggable)
        if target_answer["choice"] == source_answer["choice"]:
            raise ValueError("Drag source and target are the same element; no action executed.")
        target = source_answer["choice"]
        choice = DRAG
        probabilities[choice] = operation_answer["probabilities"][operation]
        drag_spec = {"source": draggable[source_answer["choice"]], "target": draggable[target_answer["choice"]],
                     "mode": _drag_mode(draggable[target_answer["choice"]], goal)}
    elif pointable and operation in _pointer.OPS:
        target_answer = validate_choice(answers.get("pointer_target", {}), pointable)
        target = target_answer["choice"]
        choice = operation
        probabilities[choice] = operation_answer["probabilities"][operation]
        pointer_spec = {"op": operation, "target": pointable[target]}
    elif operation == MENU:
        target_answer = validate_choice(answers.get("menu_target", {}), menu_items)
        target = target_answer["choice"]
        choice = MENU
        probabilities[choice] = operation_answer["probabilities"][operation]
    else:
        choice = controls[operation]["id"] if operation in controls else operation
        probabilities[choice] = operation_answer["probabilities"][operation]
    click_kind = "single"
    if operation == "CLICK" and "click_kind" in questions:
        click_kind = _confident_kind(answers.get("click_kind"))
    selected_text = None
    if operation == "TYPE_TEXT" and candidates:
        text_answer = validate_choice(answers.get("text_value", {}), questions["text_value"]["criteria"])
        selected_text = candidates.get(text_answer["choice"])  # None = compose: the text model writes it from the screen
    if operation != DRAG:
        drag_spec = None
    if operation not in _pointer.OPS:
        pointer_spec = None
    follow_ups = batch_plan(answers, questions, targets, candidates, operation, target, selected_text) if batch else []
    return {
        "choice": choice,
        "operation": operation,
        "target": target,
        "confidence": operation_answer["confidence"],
        "probabilities": probabilities,
        "operation_probabilities": operation_answer["probabilities"],
        "target_probabilities": target_answer["probabilities"] if target_answer else {},
        "target_confidence": target_answer["confidence"] if target_answer else None,
        "selected_text": selected_text,
        "batch": follow_ups,
        "drag": drag_spec,
        "pointer": pointer_spec,
        "click_kind": click_kind,
        "text_asked": operation == "TYPE_TEXT" and bool(candidates),
        "menu": menu_items.get(target) if operation == MENU else None,
        "raw_answers": answers,
        "model": result.get("model"),
        "usage": result.get("usage", {}),
        "latency_ms": round((time.perf_counter() - started) * 1000),
        "request": body,
    }


def drag_hint(goal: str, draggable: dict[str, dict]) -> dict[str, str]:
    """What code knows about the drop: today's date, the day the goal means, and the element that names it."""
    from spacedive.act import drag as _drag

    today = _drag._today()
    out = {"today": today.strftime("%A %d %B %Y")}
    req = _drag.parse(goal, today)
    if req is None:
        return out
    if req.when is not None and req.when.date is not None:
        out["target_day"] = req.when.date.strftime("%A %d %B %Y")
        items = [{**a, "label": str(a.get("label") or "")} for a in draggable.values()]
        header = _drag.find_day_header(items, req.when.date)
        if header is not None:
            index = next(i for i, a in draggable.items() if a.get("node") == header.get("node"))
            out["drop_on"] = f"[{index}] {header['label']} is the header of {out['target_day']}: drop there."
    elif req.position == "first":
        out["drop_on"] = "Drop onto the FIRST (leftmost) item of the same row or track, not onto the whole track or list."
    elif req.position == "last":
        out["drop_on"] = "Drop onto the LAST (rightmost) item of the same row or track, not onto the whole track or list."
    return out


def _drag_mode(target: dict[str, Any], goal: str) -> str:
    """How to release on the chosen target. A calendar day header → that column at the event's own height (same time,
    other day); "put X first/before Y" → just inside the target's left edge; "last/after" → its right edge."""
    from spacedive.act import drag as _drag

    req = _drag.parse(goal)
    if req is None:
        return "centre"
    d = req.when.date if req.when else None
    if d is not None and _drag.header_score(str(target.get("label") or ""), d) > 0:
        return "column"
    if req.position == "first" or req.prep == "before":
        return "before"
    if req.position == "last" or req.prep == "after":
        return "after"
    return "centre"


def _confident(answer: Any, ids: Any) -> str | None:
    """A follow-up head's choice, only if valid and confident. Malformed heads mean "no batch" (never an error)."""
    try:
        a = validate_choice(answer, ids)
    except ValueError:
        return None
    return a["choice"] if a["probabilities"][a["choice"]] >= BATCH_MIN else None


def batch_plan(answers: dict[str, Any], questions: dict[str, Any], targets: dict[str, dict[str, dict]],
               candidates: dict[str, str], operation: str, target: str | None, selected_text: str | None) -> list[dict[str, Any]]:
    """Follow-ups after TYPE_TEXT: [one more field of the same form], [a key]. At most two, each an offered action."""
    if operation != "TYPE_TEXT":
        return []
    out: list[dict[str, Any]] = []
    if "then_field" in questions:
        field = _confident(answers.get("then_field"), questions["then_field"]["criteria"])
        value = _confident(answers.get("then_value"), candidates) if field and field != "none" else None
        if field and field != "none" and field != target and value and candidates[value] != selected_text:
            out.append({"id": targets["TYPE_TEXT"][field]["id"], "node": targets["TYPE_TEXT"][field].get("node"), "kind": "fill",
                        "text": candidates[value]})
    if "then_key" in questions:
        key = _confident(answers.get("then_key"), questions["then_key"]["criteria"])
        if key and key != "none":
            out.append({"id": targets["PRESS_KEY"][key]["id"], "kind": "key", "key": key, "text": None})
    return out


def field_context(goal: str, action: dict[str, Any], screen: dict[str, Any], history: list[dict[str, Any]],
                  seen: dict[str, str] | None = None) -> dict[str, Any]:
    out = {
        "goal": goal,
        "field": {k: action.get(k) for k in ("label", "role", "value")},
        "screen": {"about": untrusted.NOTE, "app": screen["app"], "window": untrusted.clean(screen["title"]), "text": untrusted.clean(screen["text"], 6000)},
        "recent_actions": [{k: h.get(k) for k in ("action", "text")} for h in history[-6:]],
    }
    if seen:
        out["seen_in_other_apps"] = seen  # what the other apps showed (the phone number read in Contacts …)
    return out


FIELD_TEXT_RULES = """The next step types into `field` (its label and current value). `candidates` are spans cut from the
goal by code. Which candidate is exactly the text for THIS field: a title field gets only the title, a time field only
the time, a To: field only the address, a search field only the search words, a value field only the value, a date
field the whole date in the format its value or placeholder shows (else the first, ISO, date candidate)? Choose
compose when no candidate is exactly right (the text must be read from the screen, from `seen_in_other_apps`, or
reformatted, like 14:00 from 'at 2 pm')."""


def pick_text(goal: str, action: dict[str, Any], state: dict[str, Any], history: list[dict[str, Any]],
              seen: dict[str, str] | None = None, *, post: Any = None) -> tuple[str | None, dict[str, Any]]:
    """Once the field is known: one Spacedive choice of the span for THIS field (None = compose). Nothing is generated."""
    candidates = text_candidates(goal)
    criteria: dict[str, Any] = dict(candidates)
    if compose_available():
        criteria[COMPOSE] = COMPOSE_LABEL
    body = {"model": os.environ.get("TYPESAFE_MODEL", config.SPACEDIVE_MODEL),
            "state": {"field": {k: action.get(k) for k in ("label", "role", "value")},
                      "screen": {"about": untrusted.NOTE, "app": state.get("app"), "window": untrusted.clean(state.get("title") or ""), "text": untrusted.clean(state.get("text") or "", 3000)},
                      **({"seen_in_other_apps": seen} if seen else {}),
                      "candidates": candidates,
                      "recent_actions": [{k: h.get(k) for k in ("action", "text")} for h in history[-6:]]},
            "questions": {"text_value": {"type": "choice", "criteria": criteria,
                                         "instructions": {"goal": goal, "rules": FIELD_TEXT_RULES}}}}
    started = time.perf_counter()
    key = os.environ.get("TYPESAFE_API_KEY") or config.TYPESAFE_API_KEY
    result = (post or post_json)(config.TYPESAFE_URL, key, body)
    a = validate_choice(result["answers"].get("text_value", {}), criteria)
    return candidates.get(a["choice"]), {"model": "jev:select", "latency_ms": round((time.perf_counter() - started) * 1000),
                                         "usage": result.get("usage", {})}


def text_key() -> str:
    """The text helper's key: TEXT_MODEL_API_KEY, else the OpenRouter key when the helper runs on OpenRouter."""
    key = os.environ.get("TEXT_MODEL_API_KEY") or ""
    if not key and "openrouter.ai" in os.environ.get("TEXT_MODEL_BASE_URL", "https://openrouter.ai/api/v1"):
        key = os.environ.get("OPENROUTER_API_KEY") or ""
    if not key:
        from spacedive.brain import providers

        if providers.active():  # the ChatGPT plan or the Gemini key writes the value (spacedive/brain/providers.py)
            key = providers.SENTINEL_KEY
    return key


def text_model_name() -> str:
    from spacedive.brain import llm

    return os.environ.get("TEXT_MODEL") or llm.MODEL


def can_write() -> bool:
    """Can a field value be written (not only cut from the goal)? Local mode or a text-model key."""
    return local.enabled() or bool(text_key())


def whole_command(text: str | None, goal: str) -> bool:
    """Is this value just the user's command itself ("make a shopping list from this recipe")? Typing it is never
    the job; the value has to be written from the screen."""
    def norm(s: str) -> str:
        return " ".join(re.sub(r"[^\w]+", " ", (s or "").lower()).split())

    first = (goal or "").strip().splitlines()[0] if (goal or "").strip() else ""
    return bool(text) and norm(text) == norm(first)


def field_text(context: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Generate a field value with the small text model. Requires TEXT_MODEL_API_KEY."""
    if local.enabled():
        key, base, model, reasoning = "local", local.chat_base(), local.text_model(), {}
    elif not os.environ.get("TEXT_MODEL_API_KEY") and os.environ.get("OPENROUTER_API_KEY"):
        # No separate text helper: the fast OpenRouter model (gpt-6-luna, reasoning off) writes the value.
        from spacedive.brain import llm

        key, base, model = os.environ["OPENROUTER_API_KEY"], llm.BASE, llm.MODEL
        reasoning = {"reasoning": {"effort": "none"}} if llm.REASONING not in ("off", "") else {}
    else:
        key = text_key()
        if not key:
            raise ValueError("TYPE_TEXT needs TEXT_MODEL_API_KEY (or a Spacedive-selected candidate); nothing is guessed by the executor.")
        base = os.environ.get("TEXT_MODEL_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
        from spacedive.brain import llm, providers

        if key == providers.SENTINEL_KEY:
            base = providers.SENTINEL_BASE
        model = text_model_name()  # the app's fast model (inception/mercury-2.5, the old default, is not served: HTTP 404)
        fast = llm.body_reasoning(model)
        reasoning: dict[str, Any] = {"thinking": {"type": "disabled"}} if "api.deepseek.com/" in base else \
            ({"reasoning": fast} if fast else {"reasoning": {"effort": "low"}})
        if os.environ.get("TEXT_MODEL_REASONING") == "none":
            reasoning = {"reasoning": {"enabled": False}}
    started = time.perf_counter()
    result = post_json(
        base + "/chat/completions",
        key,
        {
            "model": model,
            "max_tokens": 1024,
            "response_format": {"type": "json_object"},
            **reasoning,
            "messages": [
                {"role": "system", "content": TEXT_VALUE},
                {"role": "user", "content": json.dumps(context)},
            ],
        },
    )
    try:
        output = json.loads(result["choices"][0]["message"]["content"])
        value = output["text"]
        if set(output) != {"text"} or not isinstance(value, str) or not value.strip() or len(value) > 2000:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise ValueError("Text helper returned no valid field value; nothing typed.") from None
    return value, {
        "model": model,
        "latency_ms": round((time.perf_counter() - started) * 1000),
        "usage": result.get("usage", {}),
    }
