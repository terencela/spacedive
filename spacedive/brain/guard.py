"""Commands that belong to the screen in front, whatever the first intent pass or the router thinks.

* "type blue running shoes in the search box and press enter": a field on the screen is named. Typing blind into
  whatever has focus (type_text) or opening Google (web_search) is wrong; the screen loop finds that field.
* "open the command palette with command K and go to Settings": a keyboard shortcut is named. It is pressed in
  the app in front, then the rest runs there. Never Spotlight, never the System Settings app, never split in two.

``reroute(plan)`` turns such a plan into a screen task (or, for "press command K" alone, into that exact
shortcut). ``screen_bound(utterance)`` tells the router to keep it on the desktop loop.
"""
from __future__ import annotations

import dataclasses
import re
from typing import Any

from spacedive.act import named_keys

# "in the search box", "into the quantity field", "in cell B2", "ins Suchfeld", "in das Feld Name", "dans le champ"
FIELD_NOUNS = (r"box|field|search\s*bar|address\s*bar|input|textbox|text\s*box|text\s*area|cell|column|form|"
               r"feld|suchfeld|textfeld|eingabefeld|suchleiste|adressleiste|zelle|spalte|champ|campo|casilla|casella|celda|cella")
_FIELD_REF = re.compile(
    rf"\b(?:in|into|inside|in\s+to|on|ins|im|in\s+(?:das|die|den|dem)|dans|sur|nel|nella|en|no|na|em)\s+"
    rf"(?:(?:the|this|that|a|le|la|il|el|o)\s+)?(?:[\w'-]+\s+){{0,3}}?(?:{FIELD_NOUNS})\b"
    rf"|\b(?:in|into|to|ins)\s+(?:cells?\s+)?(?-i:[A-Z]{{1,2}}\d{{1,4}})\b",
    re.I,
)
TYPING_ACTIONS = ("type_text", "web_search", "open_website", "new_item")


def names_field(utterance: str) -> bool:
    """Does the command name a place on the screen to type into ("in the search box", "into cell B2")?"""
    return bool(_FIELD_REF.search(utterance or ""))


def screen_bound(utterance: str) -> str | None:
    """'keys' when a shortcut is named, 'field' when a field on the screen is named, else None."""
    if named_keys.find(utterance or ""):
        return "keys"
    if names_field(utterance):
        return "field"
    return None


APPLE_ITEM = re.compile(r"^(?:please\s+)?(?:(?:make|create|take|write|add|jot down|new)\s+(?:a\s+|me\s+a\s+)?(?:quick\s+)?note\b|note\s*:|"
                        r"remind me\b|(?:add|put)\b.*\b(?:to|in|on) my (?:calendar|reminders)\b|"
                        r"(?:mach|erstell|schreib)\w*\s+(?:mir\s+)?(?:eine\s+)?notiz\b|erinnere mich\b)", re.I)


def reroute(plan: Any) -> Any:
    """The plan to run. Unchanged unless the command names a shortcut or a field on the screen."""
    u = getattr(plan, "utterance", "") or ""
    if plan.action in ("stop", "none", "no_model"):  # no_model: nothing can run it (spacedive/brain/providers.no_model)
        return plan
    if plan.action in ("new_item", "type_text", "open_app") and APPLE_ITEM.search(u):
        # "make a note: …", "remind me …", "add to my calendar …": the Notes/Reminders/Calendar route, never ⌘N and
        # typing into whatever app is in front (real run: "make a note: …" typed into a new Safari window)
        return dataclasses.replace(plan, action="task", args={"compound": False}, confidence=max(plan.confidence, 0.9))
    combo = named_keys.find(u)
    if combo is not None and named_keys.only_keys(u, combo):
        if plan.action == "shortcut" and plan.args.get("combo"):
            return plan
        args = {**plan.args, "shortcut": combo.spec, "combo": (combo.key, list(combo.mods)), "label": combo.label,
                "compound": False}
        return dataclasses.replace(plan, action="shortcut", args=args, confidence=max(plan.confidence, 0.9))
    if combo is not None or (plan.action in TYPING_ACTIONS and names_field(u)):
        if plan.action == "task" and not plan.args.get("compound"):
            return plan
        args = {k: v for k, v in plan.args.items() if k not in ("text", "query", "engine", "submit", "url", "site", "shortcut")}
        args["compound"] = False  # one goal for the screen loop: "… with command K and go to Settings" is not two commands
        return dataclasses.replace(plan, action="task", args=args, confidence=max(plan.confidence, 0.9))
    return plan
