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
APPEND_WORDS = re.compile(r"\b(add|append|insert|also|another|more|füge|ergänze|hänge|zusätzlich|noch)\b", re.I)  # kept for callers
_WORD = re.compile(r"\w+", re.U)


@dataclass
class Plan:
    mode: str          # "replace" | "insert"
    text: str          # what goes in at the caret (insert) or the whole new value (replace)
    expect: str        # the field's whole value afterwards
    at_end: bool       # insert: move the caret to the end first
    span: tuple[int, int] | None = None  # insert: (start, length) to select first: one line written over in place


def _words(s: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(s or "")}


def same_line(a: str, b: str) -> float:
    """How much `b` reads as an edited `a` (0..1): most words shared and the characters mostly the same. A new list
    item next to a look-alike ("- buy milk" / "- buy eggs") shares too few words to count."""
    import difflib

    wa, wb = _words(a), _words(b)
    if len(wa & wb) < 2:
        return 0.0
    jac = len(wa & wb) / len(wa | wb)
    if jac < 0.5:
        return 0.0
    return min(jac + 0.25, difflib.SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio())


SAME_LINE = 0.6


def _lines(value: str) -> list[tuple[int, str]]:
    out, at = [], 0
    for line in value.split("\n"):
        out.append((at, line))
        at += len(line) + 1
    return out


def plan(goal: str, role: str, value: str | None, text: str, selected: int = 0) -> Plan:
    """What typing `text` should do to a field holding `value`, decided from the field and the text itself.

    * empty field, one-line field, or a selection: the text replaces it (typed over, like a person would);
    * the text is an edited version of one line already there (a fix, a new time, a new amount): that line is
      written over in place, every other line stays exactly as it was;
    * the text is a rewrite of the whole value (shares most of it, or holds several of its lines): it replaces all;
    * the text is already there: nothing changes;
    * the request says to replace and the field holds only one line: replace;
    * otherwise the text is new and goes at the end, on a new line."""
    value = value or ""
    role_l = (role or "").lower()
    multi = role in MULTILINE_ROLES or role_l in MULTILINE_ROLES or role_l in ("textarea", "axtextarea")
    if not value.strip() or not multi:
        return Plan("replace", text, text, False)
    if selected > 0:
        return Plan("insert", text, "", False)  # the selection is replaced, like typing over it
    new = text.strip()
    if new and new in value:
        return Plan("replace", value, value, False)  # already there: setting the same value changes nothing
    lines = [(at, ln) for at, ln in _lines(value) if ln.strip()]
    if "\n" not in new and len(lines) > 1:
        best, at, old = max(((same_line(ln, new), at, ln) for at, ln in lines), default=(0.0, 0, ""))
        if best >= SAME_LINE:
            lead = len(old) - len(old.lstrip())
            tail = len(old.rstrip())
            start, length = at + lead, tail - lead
            return Plan("insert", new, value[:start] + new + value[start + length:], False, (start, length))
    if "\n" in new:
        kept = sum(1 for _, ln in lines if any(same_line(ln, t) >= SAME_LINE or ln.strip() == t.strip()
                                               for t in new.split("\n") if t.strip()))
        if kept >= max(1, len(lines) // 2):
            return Plan("replace", text, text, False)
    if len(lines) <= 1 and (REPLACE_WORDS.search(goal or "") or same_line(value, new) >= SAME_LINE):
        return Plan("replace", text, text, False)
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


def _check_stop() -> None:
    """A stop (Esc, the talk key, Stop) also holds back Accessibility writes: no text lands after it."""
    from spacedive.act import synth

    if synth.stop_requested():
        raise synth.Stopped("stopped before this text was written")


def _set(el: Any, attr: str, value: Any) -> bool:
    import ApplicationServices as AS  # type: ignore

    _check_stop()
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


def not_in_front(pid: int, name: str | None = None, what: str = "Typing") -> NotInFront:
    who = name or app_label(pid)
    return NotInFront(f"{what} stopped: {who[:1].upper() + who[1:]} is not in front, so the keys would land somewhere else.")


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


class FieldChanged(RuntimeError):
    """The field's text changed between reading it and writing to it (the person typed): nothing was written."""


def _unchanged(f: Field, before: str) -> None:
    """Right before an Accessibility write: the field must still hold what it held when the write was planned."""
    if _value(f) != before:
        try:
            from spacedive.see.desktop import StaleScreen
        except Exception:  # noqa: BLE001  (no desktop module, e.g. off macOS)
            raise FieldChanged("The field changed. Observe again.") from None
        raise StaleScreen("The field changed. Observe again.")


def _aim(f: Field, p: Plan, before: str) -> None:
    """Put the selection where the plan writes: over everything for a replace, after the last character to append."""
    if p.mode == "replace" and before:
        f.select(0, len(before))
    elif p.mode == "insert" and p.span:
        f.select(*p.span)
    elif p.mode == "insert" and p.at_end:
        f.select(len(before), 0)


# Chromium and Electron fields (Gmail, ChatGPT, Slack, Notion) show a write a few milliseconds after it was made:
# the read-back is repeated for up to READBACK_S before a write counts as not taken.
READBACK_S = 0.2
READBACK_STEP_S = 0.01


def _reads_back(check: Any, sleep: Any) -> bool:
    for _ in range(int(READBACK_S / READBACK_STEP_S) + 1):
        if check():
            return True
        sleep(READBACK_STEP_S)
    return False


def _by_placing(f: Field, p: Plan, before: str, set_value: Any, sleep: Any = time.sleep) -> str:
    """Write the text over the selection (kAXSelectedText). "ok" when the field then reads as planned, "wrote" when
    the write was taken but never read back as planned, "" when nothing was written."""
    if not (f.settable("AXSelectedText") and f.set("AXSelectedText", p.text)):
        return ""
    return "ok" if _reads_back(lambda: landed(before, _value(f), p), sleep) else "wrote"


def _by_setting(f: Field, p: Plan, before: str, set_value: Any, sleep: Any = time.sleep) -> str:
    """Set the whole value to what the field should hold afterwards. "ok" only on an exact read-back."""
    goal = p.expect or before + p.text
    if set_value is None and not f.settable("AXValue"):
        return ""
    wrote = set_value(goal) if set_value is not None else f.set("AXValue", goal)
    if not wrote:
        return ""
    return "ok" if _reads_back(lambda: _value(f) == goal, sleep) else "wrote"


_AX_WAYS = ((PLACED, _by_placing), (SET_VALUE, _by_setting))


def type_into(el: Any, text: str, *, goal: str, role: str, pid: int, set_value: Any = None, click: Any = None,
              keys: Any = None, front: Any = None, field: Field | None = None, name: str | None = None,
              sleep: Any = time.sleep) -> str:
    """Type `text` into the element; returns PLACED, SET_VALUE or KEYS.

    Accessibility first (it reaches the field wherever it is), real keys last. Keys only ever go out while the
    target app is in front, since macOS hands them to the front app; otherwise NotInFront is raised and nothing is
    typed. A write that was taken but could not be read back as planned is never followed by keys that would add
    the text a second time: keys go out only while the field still holds what it held before, or over a selection
    of all of it. `click()` clicks the element's centre (pixel path), `keys(text, replace, pid)` sends key events,
    `front()` gives the front app's pid, `name` the app's name for the message."""
    _check_stop()
    f = field or ax_field(el)
    front = front or _front_pid
    before = _value(f)
    clicked = False
    if not f.set("AXFocused", True):  # some fields (web views, custom editors) refuse focus: a click gives it
        if click is None:
            raise RuntimeError("The field took no focus and has no point to click")
        _check_stop()
        click()
        clicked = True
    before = _value(f)  # read again after focus: what focusing did is ours; later changes are the person's
    p = plan(goal, role, before, text, f.selected())
    _aim(f, p, before)
    unverified = ""
    for how, way in _AX_WAYS:
        _check_stop()
        if not unverified:
            _unchanged(f, before)  # the person may have typed since: never write over their text
        got = way(f, p, before, set_value, sleep)
        if got == "ok":
            return how
        if got == "wrote" and not unverified:
            unverified = how
    now = _value(f)
    if unverified and now != before:
        if landed(before, now, p):
            return unverified  # it arrived after all, just later than the read-back waited
        if p.mode != "replace":
            # Something changed after a write that said it worked: typing the text again would double it.
            return unverified
    _check_stop()
    if not _target_in_front(pid, front, None if clicked else click):
        raise not_in_front(pid, name)
    _check_stop()
    (keys or _send_keys)(p.text, p.mode == "replace" and bool(before or now), pid)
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


def secure_input_on() -> bool:
    """macOS Secure Input is on (a password prompt holds the keyboard). False when it cannot be read."""
    try:
        import ctypes

        carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        carbon.IsSecureEventInputEnabled.restype = ctypes.c_bool
        return bool(carbon.IsSecureEventInputEnabled())
    except Exception:  # noqa: BLE001
        return False


SECURE_PAUSE = "Paused: a password prompt is open. Finish it, then say go on."


def focused_is_secure() -> bool:
    """The front app's focused element is a password field (its own prompt holds Secure Input)."""
    try:
        import ApplicationServices as AS  # type: ignore

        app = _get(AS.AXUIElementCreateSystemWide(), "AXFocusedApplication")
        el = _get(app, "AXFocusedUIElement") if app is not None else None
        return el is not None and str(_get(el, "AXSubrole") or "") == "AXSecureTextField"
    except Exception:  # noqa: BLE001
        return False


def guard_secure_input(pid: int | None, front: Any = None, secure: Any = None, own_field: Any = None) -> None:
    """No keys while a password prompt of another app holds Secure Input. The front app's own password field is
    fine (the keys go to it, as asked), and so is the target app being in front."""
    from spacedive.act import synth

    if not (secure or secure_input_on)():
        return
    if (own_field or focused_is_secure)():
        return
    now = (front or _front_pid)()
    if not pid or now != pid:
        raise synth.Stopped(SECURE_PAUSE)


def _send_keys(text: str, replace: bool, pid: int, front: Any = None, secure: Any = None) -> None:
    from spacedive.see.desktop import Desktop

    guard_secure_input(pid, front, secure)
    if replace:
        _select_all_keys(pid)
    Desktop.type_unicode(text, pid=pid, front=front)


def _select_all_keys(pid: int) -> None:
    from spacedive.act import bg_input
    from spacedive.live.hands import combo_events

    code, flags = combo_events("cmd+a")
    bg_input.key_to_pid(pid, code, flags=flags)
