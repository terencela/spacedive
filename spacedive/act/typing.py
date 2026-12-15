"""Putting text into a field on the real desktop, and deciding what the field should read afterwards.

``plan()`` (pure, shared with the eval desktop spacedive/evals/webdesk.py) settles replace vs. append and the value the
field must end up with; ``landed()`` checks a read-back against that plan.

``type_into()`` then tries the quiet ways before the loud one:

* the field gets focus (a click on it only when it refuses);
* **placed**: the text is written over the selection through Accessibility, exactly where typing would put it
  (a replace selects everything first; an append moves the caret to the end of a multi-line editor);
* **set-value**: the field's whole value becomes the planned result;
* **keys**: real key events. macOS gives keys to whichever app is in front, so they go out only once the target is
  there (one click on the field, then up to ``FRONT_GRACE_S``). If it never comes forward, nothing is typed and
  ``NotInFront`` says so.

Every Accessibility way counts only when the field reads back as planned; a field that ignores the write (many web
views) falls through to the next way.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

MULTILINE_ROLES = {"AXTextArea", "AXWebArea", "textarea", "webarea"}
REPLACE_WORDS = re.compile(
    r"\b(replace|overwrite|instead|rewrite|clear|(?:change|set(?!\s+up\b)|update|edit)\s+(?:[\w'-]+\s+){0,5}?to|rename|"
    r"ersetze|ersetzen|überschreib\w*|stattdessen|ändere\s+.*\s+(?:auf|zu|in)|umbenennen|benenne)\b", re.I)
APPEND_WORDS = re.compile(r"\b(add|append|insert|also|another|more|line|item|füge|ergänze|hänge|zusätzlich|noch)\b", re.I)


@dataclass
class Plan:
    mode: str          # "replace" | "insert"
    text: str          # what goes in at the caret (insert) or the whole new value (replace)
    expect: str        # the field's whole value afterwards
    at_end: bool       # insert: move the caret to the end first


def plan(goal: str, role: str, value: str | None, text: str, selected: int = 0) -> Plan:
    """Replace when the field is empty, holds a selection, is a one-line field, or the user asked to replace.
    Insert (at the end, on a new line) into a multi-line editor that already holds text."""
    value = value or ""
    role_l = (role or "").lower()
    multi = role in MULTILINE_ROLES or role_l in MULTILINE_ROLES or role_l in ("textarea", "axtextarea")
    if not value.strip() or not multi:
        return Plan("replace", text, text, False)
    if selected > 0:
        return Plan("insert", text, "", False)  # the selection is replaced, like typing over it
    if REPLACE_WORDS.search(goal or "") and not APPEND_WORDS.search(goal or ""):
        return Plan("replace", text, text, False)
    if text.strip() and text.strip() in value:
        return Plan("replace", value, value, False)  # already there: setting the same value changes nothing
    sep = "" if value.endswith(("\n", " ")) or text.startswith(("\n", " ")) else "\n"
    return Plan("insert", sep + text, value + sep + text, True)


def landed(before: str, after: str, p: Plan) -> bool:
    norm = lambda s: " ".join((s or "").split())  # noqa: E731
    if after and set(after) <= {"•", "●"}:  # a secure field shows only its length
        return len(after) == len(p.expect or p.text)
    if p.mode == "replace":
        return norm(after) == norm(p.expect) or (bool(norm(p.text)) and norm(p.text) in norm(after) and len(norm(after)) <= len(norm(p.text)) + 2)
    want = norm(p.text)
    return bool(want) and want in norm(after) and norm(after) != norm(before)


# ------------------------------------------------------------------ the real desktop


def _get(el: Any, attr: str) -> Any:
    import ApplicationServices as AS  # type: ignore

    try:
        err, v = AS.AXUIElementCopyAttributeValue(el, attr, None)
        return v if err == 0 else None
    except Exception:  # noqa: BLE001
        return None


def _settable(el: Any, attr: str) -> bool:
    import ApplicationServices as AS  # type: ignore

    try:
        err, ok = AS.AXUIElementIsAttributeSettable(el, attr, None)
        return err == 0 and bool(ok)
    except Exception:  # noqa: BLE001
        return False


def _set(el: Any, attr: str, value: Any) -> bool:
    import ApplicationServices as AS  # type: ignore

    try:
        return AS.AXUIElementSetAttributeValue(el, attr, value) == 0
    except Exception:  # noqa: BLE001
        return False


def _selected_len(el: Any) -> int:
    rng = _get(el, "AXSelectedTextRange")
    if rng is None:
        return 0
    try:
        import ApplicationServices as AS  # type: ignore

        ok, r = AS.AXValueGetValue(rng, AS.kAXValueCFRangeType, None)
        return int(r.length) if ok else 0
    except Exception:  # noqa: BLE001
        return 0


# How long a clicked app gets to come to the front before typing gives up. Activation after a click is normally
# done within two or three screen refreshes (~50 ms); Electron and Java apps that redraw their window first were seen
# taking close to half a second. 0.6 s leaves room for those and still feels like one beat to the person watching.
FRONT_GRACE_S = 0.6
# How often the front app is checked while waiting: 25 ms is a bit over one refresh at 60 Hz, so the keys start in
# the frame the app came up in without spinning the CPU.
FRONT_CHECK_EVERY_S = 0.025

# What type_into reports, for the step log (desktop.typed_via)
PLACED = "placed"        # written at the caret through Accessibility, the way typing would
SET_VALUE = "set-value"  # the field's whole value was set to the planned result
KEYS = "keys"            # real key events, sent while the target app was in front


def front_within(pid: int, *, grace: float = FRONT_GRACE_S, front: Any = None, sleep: Any = time.sleep) -> bool:
    """True as soon as app `pid` is the front app; False once `grace` seconds have gone by without it."""
    if front is None:
        from spacedive.act import bg_input

        front = bg_input.frontmost_pid
    give_up = time.monotonic() + grace
    while front() != pid:
        if time.monotonic() >= give_up:
            return False
        sleep(FRONT_CHECK_EVERY_S)
    return True


class NotInFront(RuntimeError):
    """Key events go to whichever app is in front. The target was not, so nothing was typed."""


def app_label(pid: int) -> str:
    """The app's name as the Dock shows it, for messages ("the app" when unknown)."""
    try:
        from AppKit import NSRunningApplication  # type: ignore

        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        name = app.localizedName() if app is not None else None
        return str(name) if name else "the app"
    except Exception:  # noqa: BLE001
        return "the app"


def not_in_front(pid: int, name: str | None = None) -> NotInFront:
    who = name or app_label(pid)
    return NotInFront(f"Typing stopped: {who[:1].upper() + who[1:]} is not in front, so the keys would land somewhere else.")


@dataclass
class Field:
    """What ``type_into`` needs of one text element. The real desktop builds it from an AX element; tests from a fake."""
    get: Any            # attr -> value
    settable: Any       # attr -> bool
    set: Any            # (attr, value) -> bool
    selected: Any       # () -> length of the selection
    select: Any         # (start, length) -> bool: set the selected range


def ax_field(el: Any) -> Field:
    def select(start: int, length: int) -> bool:
        try:
            import ApplicationServices as AS  # type: ignore

            return _set(el, "AXSelectedTextRange", AS.AXValueCreate(AS.kAXValueCFRangeType, (start, length)))
        except Exception:  # noqa: BLE001
            return False

    return Field(get=lambda a: _get(el, a), settable=lambda a: _settable(el, a), set=lambda a, v: _set(el, a, v),
                 selected=lambda: _selected_len(el), select=select)


def _value(f: Field) -> str:
    return str(f.get("AXValue") or "")


def _aim(f: Field, p: Plan, before: str) -> None:
    """Put the selection where the plan writes: over everything for a replace, after the last character to append."""
    if p.mode == "replace" and before:
        f.select(0, len(before))
    elif p.mode == "insert" and p.at_end:
        f.select(len(before), 0)


def _by_placing(f: Field, p: Plan, before: str, set_value: Any) -> bool:
    """Write the text over the selection (kAXSelectedText). Counts only when the field then reads as planned."""
    return f.settable("AXSelectedText") and f.set("AXSelectedText", p.text) and landed(before, _value(f), p)


def _by_setting(f: Field, p: Plan, before: str, set_value: Any) -> bool:
    """Set the whole value to what the field should hold afterwards. Counts only on an exact read-back."""
    goal = p.expect or before + p.text
    if set_value is None and not f.settable("AXValue"):
        return False
    wrote = set_value(goal) if set_value is not None else f.set("AXValue", goal)
    return bool(wrote) and _value(f) == goal


_AX_WAYS = ((PLACED, _by_placing), (SET_VALUE, _by_setting))


def type_into(el: Any, text: str, *, goal: str, role: str, pid: int, set_value: Any = None, click: Any = None,
              keys: Any = None, front: Any = None, field: Field | None = None, name: str | None = None) -> str:
    """Type `text` into the element; returns PLACED, SET_VALUE or KEYS.

    Accessibility first (it reaches the field wherever it is), real keys last. Keys only ever go out while the
    target app is in front, since macOS hands them to the front app; otherwise NotInFront is raised and nothing is
    typed. `click()` clicks the element's centre (pixel path), `keys(text, replace, pid)` sends key events,
    `front()` gives the front app's pid, `name` the app's name for the message."""
    f = field or ax_field(el)
    front = front or _front_pid
    before = _value(f)
    clicked = False
    if not f.set("AXFocused", True):  # some fields (web views, custom editors) refuse focus: a click gives it
        if click is None:
            raise RuntimeError("The field took no focus and has no point to click")
        click()
        clicked = True
    p = plan(goal, role, before, text, f.selected())
    _aim(f, p, before)
    for how, way in _AX_WAYS:
        if way(f, p, before, set_value):
            return how
    if not _target_in_front(pid, front, None if clicked else click):
        raise not_in_front(pid, name)
    (keys or _send_keys)(p.text, p.mode == "replace" and bool(before), pid)
    return KEYS


def _target_in_front(pid: int, front: Any, click: Any) -> bool:
    """Keys need the target in front. `click` is the one try to bring it there (None: already clicked, or no point
    to click); then it gets FRONT_GRACE_S to arrive."""
    if front() == pid:
        return True
    if click is not None:
        click()
    return front_within(pid, front=front)


def _front_pid() -> int | None:
    from spacedive.act import bg_input

    return bg_input.frontmost_pid()


def _send_keys(text: str, replace: bool, pid: int) -> None:
    from spacedive.see.desktop import Desktop

    if replace:
        _select_all_keys(pid)
    Desktop.type_unicode(text)


def _select_all_keys(pid: int) -> None:
    from spacedive.act import bg_input
    from spacedive.live.hands import combo_events

    code, flags = combo_events("cmd+a")
    bg_input.key_to_pid(pid, code, flags=flags)
