"""Safety around every task: pause everything, read-only apps, orders written on the screen, the payload a risky
step sends, and undo of the last step. The approval broker (spacedive/broker) asks this module before every step.

Pause everything (the panel's kill switch, buddy event {"event":"pause_all","on":true|false}):
    on  → the running task stops, held keys and buttons are let go, every new command and every step is refused
          with one line ("Spacedive is paused. Resume it in the menu bar."). Kept in <data>/runtime/safety.json,
          so a restart stays paused. off → normal.

Read-only apps (setting read_only_apps, `spacedive settings read-only add|remove|list APP`): in those apps only
free steps run (read, point, scroll, look). Anything else is refused, never asked: "<App> is read-only for Spacedive."

One record per task (one per command generation, spacedive/control.py):
- the goal (what the person said stays visible when screen text is scrubbed, spacedive/scrub.py),
- orders found on the screen (spacedive/brain/untrusted.py `orders`): the next step that is not free asks first,
- what this task typed and into which field, the text fields last read: the countdown's `detail`
  {"app","to","subject","text"} for a send/post/submit/pay step.

The clipboard reaches a prompt only when the command mentions it (`clipboard_for`: paste, clipboard, copied,
Zwischenablage, "this text" …).

Undo (buddy event {"event":"undo_last"}): ⌘Z once in the app of the last step that ⌘Z can reverse (typing, paste,
cut, delete key, a drag in a document); the panel gets "Undid “…”".
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

PAUSED_LINE = "Spacedive is paused. Resume it in the menu bar."
NOTHING_TO_UNDO = "Nothing to undo."
READ_ONLY_ENV = "SPACEDIVE_READ_ONLY_APPS"
FREE = frozenset({"point", "scroll", "wait", "observe", "read", "done", "snapshot", "look"})
DETAIL_MAX = 400
UNDO_KEEP = 20

_LOCK = threading.Lock()
_PAUSED = [False]

# ------------------------------------------------------------------ pause everything


def state_path() -> Path:
    if os.environ.get("SPACEDIVE_SAFETY_FILE"):
        return Path(os.environ["SPACEDIVE_SAFETY_FILE"])
    from spacedive import config

    return config.DATA / "runtime" / "safety.json"


def paused() -> bool:
    return _PAUSED[0]


def restore() -> bool:
    """At start: a pause set before a restart is still on. Returns the paused state."""
    try:
        _PAUSED[0] = bool(json.loads(state_path().read_text()).get("paused"))
    except (OSError, ValueError, AttributeError):
        _PAUSED[0] = False
    return _PAUSED[0]


def _save() -> None:
    p = state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps({"paused": _PAUSED[0], "at": time.time()}))
        os.replace(tmp, p)
    except OSError:
        pass  # a read-only home: the pause still holds for this run


def set_paused(on: bool, *, stop: Callable[[], Any] | None = None, release: Callable[[], Any] | None = None) -> bool:
    """Turn the kill switch on or off. On: stop the running task and let go of held input at once."""
    _PAUSED[0] = bool(on)
    _save()
    if on:
        for f in (stop or _stop_task, release or _release_held):
            try:
                f()
            except Exception:  # noqa: BLE001  (pausing never fails)
                pass
    print(f"  ■ paused everything" if on else "  ▶ resumed", flush=True)
    _panel_state()
    return _PAUSED[0]


def _stop_task() -> None:
    from spacedive import control

    if control.task_active():
        control.cancel_task()
    control.new_task()  # the stopped command's generation is over


def _release_held() -> None:
    from spacedive.act import synth

    synth.release_held()


def _buddy() -> Any:
    """The running buddy, or None (never starts one)."""
    try:
        from spacedive.pointer import buddy

        b = buddy._BUDDY
        if b is not None and b.proc is not None and b.proc.poll() is None:
            return b
    except Exception:  # noqa: BLE001
        pass
    return None


def _panel_state() -> None:
    b = _buddy()
    if b is not None:
        try:
            b.panel_state()
        except Exception:  # noqa: BLE001
            pass


def say(line: str) -> bool:
    """One short line for the person: the caption by the companion (printed too). False when no buddy runs."""
    print(f"  · {line}", flush=True)
    b = _buddy()
    if b is None:
        return False
    try:
        return bool(b.caption(line, secs=3.0))
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ read-only apps


def _app_key(name: str) -> str:
    return re.sub(r"\.app$", "", " ".join(str(name or "").split()), flags=re.I).casefold()


def read_only_apps() -> list[str]:
    """The saved list (Settings file first; the environment when there is no Settings file)."""
    raw = ""
    try:
        from spacedive import settings

        env = settings.read_env()
        raw = env.get(READ_ONLY_ENV, "") if env or settings.env_path().exists() else os.environ.get(READ_ONLY_ENV, "")
    except Exception:  # noqa: BLE001
        raw = os.environ.get(READ_ONLY_ENV, "")
    out: list[str] = []
    for part in raw.split(","):
        name = " ".join(part.split())
        if name and _app_key(name) not in {_app_key(x) for x in out}:
            out.append(name)
    return out


# Apps that hold passwords or the login itself: always read-only, whatever the saved list says. Spacedive may look
# at them and say what it sees, but never clicks or types there (the person does that part).
# The system's own prompts are in the list too: a permission request ("… would like to access …"), the accessibility
# warning, and "downloaded from the internet, open it?". Only the person answers those.
ALWAYS_READ_ONLY = ("Keychain Access", "Passwords", "1Password", "Bitwarden", "KeePassXC", "Dashlane",
                    "LastPass", "Enpass", "SecurityAgent", "loginwindow", "coreautha",
                    "UserNotificationCenter", "universalAccessAuthWarn", "CoreServicesUIAgent")


def always_read_only(app: str) -> str:
    """The protected name when `app` is a password or login app (also "1Password 7", "Bitwarden Beta"), else ""."""
    key = _app_key(app)
    if not key:
        return ""
    for name in ALWAYS_READ_ONLY:
        k = _app_key(name)
        if key == k or key.startswith(k + " "):
            return name
    return ""


def is_read_only(app: str) -> str:
    """The saved name when `app` is read-only (a password or login app always is), else ""."""
    key = _app_key(app)
    if not key:
        return ""
    return always_read_only(app) or next((a for a in read_only_apps() if _app_key(a) == key), "")


SYSTEM_PROMPTS = ("SecurityAgent", "coreautha", "UserNotificationCenter", "universalAccessAuthWarn", "CoreServicesUIAgent")


def read_only_line(app: str) -> str:
    if app in SYSTEM_PROMPTS:
        from spacedive import lang

        return lang.t("Diese Systemabfrage beantwortest nur du.", "Only you can answer this system prompt.")
    return f"{app} is read-only for Spacedive."


# ------------------------------------------------------------------ one record per task


@dataclass
class Task:
    gen: int
    goal: str = ""
    app: str = ""  # front app at the last screen read
    fields: list[dict[str, str]] = field(default_factory=list)  # text fields of the last read: label, value
    typed: list[dict[str, str]] = field(default_factory=list)  # app, label, text
    orders: str = ""  # a quote of on-screen orders, waiting for the person's yes
    orders_ok: set[str] = field(default_factory=set)


_TASK: list[Task | None] = [None]


def _generation() -> int:
    try:
        from spacedive import control

        return control.generation()
    except Exception:  # noqa: BLE001
        return 0


def current() -> Task:
    gen = _generation()
    with _LOCK:
        t = _TASK[0]
        if t is None or t.gen != gen:
            t = _TASK[0] = Task(gen)
        return t


def task_goal(goal: str) -> None:
    """The command being run (spacedive/main.py run_task): what it names stays visible when screen text is scrubbed.
    A new task also ends what Undo can reach: steps of earlier tasks are no longer undone."""
    current().goal = str(goal or "")
    _TASK_STARTED[0] = time.monotonic()


def _flat(s: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", str(s).casefold())


def screen_read(state: dict[str, Any]) -> dict[str, Any]:
    """Called on every screen read (spacedive/see/desktop.py assemble_state), before anything is sent to a model:
    notes orders written on the screen, then hides secrets in the text, title, labels and values (in place)."""
    from spacedive import scrub
    from spacedive.brain import untrusted

    t = current()
    acts = state.get("actions") or []
    t.app = str(state.get("app") or t.app)
    raw = "\n".join([str(state.get("title") or ""), str(state.get("text") or "")]
                    + [str(a.get("label") or "") for a in acts if a.get("node") is not None])
    quote = untrusted.orders(raw)
    if quote and not _own_words(quote, t):
        flag_orders(quote, t)
    keep = t.goal
    state["text"] = scrub.text(state.get("text"), keep)
    state["title"] = scrub.text(state.get("title"), keep)
    fields: list[dict[str, str]] = []
    for a in acts:
        for k in ("label", "value"):
            if isinstance(a.get(k), str) and a[k]:
                a[k] = scrub.text(a[k], keep)
        if a.get("kind") == "fill" and a.get("label"):
            fields.append({"label": str(a["label"])[:60], "value": str(a.get("value") or "")[:DETAIL_MAX]})
    t.fields = fields[:40]
    return state


def _own_words(quote: str, t: Task) -> bool:
    """Text the person asked for, or that this task typed, is not an order from the page."""
    q = _flat(quote)
    if not q:
        return True
    return q in _flat(t.goal) or any(q in _flat(x.get("text", "")) for x in t.typed)


def flag_orders(quote: str, t: Task | None = None) -> None:
    t = t or current()
    quote = " ".join(quote.split())[:80]
    if quote in t.orders_ok or t.orders == quote:
        return
    t.orders = quote
    print(f"  ⚠ the screen tries to give orders: {quote!r}", flush=True)
    b = _buddy()
    if b is not None:
        try:
            b.feed.note("injection", quote)
        except Exception:  # noqa: BLE001
            pass


def orders_waiting() -> str:
    return current().orders


def orders_question(quote: str) -> str:
    return f"The page has text that tries to give me orders: “{quote}”. Go on?"


def orders_answered(yes: bool) -> None:
    t = current()
    if yes and t.orders:
        t.orders_ok.add(t.orders)
    t.orders = ""


# ------------------------------------------------------------------ the gate the broker asks


def blocked(kind: str, app: str) -> tuple[str, str]:
    """("paused" | "read_only", the line for the person) when this step must not run; ("", "") otherwise."""
    if kind in FREE:
        return "", ""
    if paused():
        return "paused", PAUSED_LINE
    ro = is_read_only(app)
    if ro:
        return "read_only", read_only_line(ro)
    return "", ""


def approved_step(kind: str, label: str, app: str, detail: str) -> None:
    """A step was allowed: typing is remembered for the countdown's detail."""
    if kind in ("type", "fill") and detail:
        t = current()
        t.typed.append({"app": app, "label": str(label or "")[:60], "text": str(detail)[:DETAIL_MAX]})
        del t.typed[:-12]


_TO = re.compile(r"^(?:to|an|à|para|recipients?|empfänger|destinataire|destinatario)\b|\bto:?$", re.I)
_SUBJECT = re.compile(r"^(?:subject|betreff|objet|oggetto|asunto|assunto|title|titel)\b", re.I)
_SKIP = re.compile(r"^(?:cc|bcc|from|von|search|suche|address|adresse)\b", re.I)


def payload(app: str) -> dict[str, str]:
    """What a risky step would send: {"app","to","subject","text"} from what this task typed (field labels To /
    Subject), filled up from the text fields last read. Secrets hidden, text at most 400 characters."""
    from spacedive import scrub

    t = current()
    out: dict[str, str] = {}
    body = ""
    for row in t.typed:
        if app and row.get("app") and _app_key(row["app"]) != _app_key(app):
            continue
        label = (row.get("label") or "").strip()
        if _TO.search(label):
            out["to"] = row["text"]
        elif _SUBJECT.search(label):
            out["subject"] = row["text"]
        elif not _SKIP.search(label):
            body = row["text"]
    for f in t.fields:  # the window as it reads now: To and Subject fields filled by hand or earlier
        label, value = f.get("label", ""), f.get("value", "")
        if not value:
            continue
        if "to" not in out and _TO.search(label):
            out["to"] = value
        elif "subject" not in out and _SUBJECT.search(label):
            out["subject"] = value
    if body:
        out["text"] = body
    if not out:
        return {}
    out = {"app": app or t.app, **out}
    return {k: scrub.text(v)[:DETAIL_MAX] for k, v in out.items() if v}


# ------------------------------------------------------------------ the clipboard


# The clipboard goes into a prompt only when the command is about it. Everything that reads it goes through here.
CLIP_WORDS = re.compile(
    r"\b(?:paste|pasted|pasting|clipboard|copied|this text|that text|the text i copied|zwischenablage|einfügen|"
    r"eingefügt|kopiert|kopierten|diesen text|den text|ce texte|presse-papiers|questo testo|appunti|este texto|"
    r"portapapeles)\b", re.I)
CLIP_MAX = 2000


def _read_clipboard() -> str:
    try:
        from AppKit import NSPasteboard, NSPasteboardTypeString  # type: ignore

        return str(NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString) or "")
    except Exception:  # noqa: BLE001
        return ""


def put_clipboard(text: str) -> bool:
    """Put `text` on the clipboard (only when the person asked: "copy the answer", spacedive/read_aloud.py). Never reads it."""
    try:
        from AppKit import NSPasteboard, NSPasteboardTypeString  # type: ignore

        board = NSPasteboard.generalPasteboard()
        board.clearContents()
        return bool(board.setString_forType_(str(text), NSPasteboardTypeString))
    except Exception:  # noqa: BLE001
        return False


def clipboard_for(goal: str, read: Callable[[], str] | None = None) -> str:
    """The clipboard text for a prompt, or "" when the command does not mention pasting, the clipboard, something
    copied or "this text". Never read otherwise. Secrets in it are hidden; at most 2000 characters."""
    if not CLIP_WORDS.search(str(goal or "")):
        return ""
    from spacedive import scrub

    return scrub.text((read or _read_clipboard)() or "", str(goal))[:CLIP_MAX]


# The person's selected text goes into a prompt only when the command is about it (like the clipboard above).
SELECT_WORDS = re.compile(
    r"\b(?:selected|selection|highlighted|this text|markiert\w*|auswahl|ausgewählt\w*|sélection(?:né|née|nés|nées)?|"
    r"selezionat[oaie]|selezione|seleccionad[oa]s?|selección)\b", re.I)
SELECT_MAX = 2000
SELECT_AX_TIMEOUT_S = 0.25


def _read_selection() -> str:
    """The focused element's selected text (Accessibility), "" when there is none or the app does not answer."""
    try:
        import ApplicationServices as AS  # type: ignore

        system = AS.AXUIElementCreateSystemWide()
        AS.AXUIElementSetMessagingTimeout(system, SELECT_AX_TIMEOUT_S)
        err, el = AS.AXUIElementCopyAttributeValue(system, "AXFocusedUIElement", None)
        if err != 0 or el is None:
            return ""
        AS.AXUIElementSetMessagingTimeout(el, SELECT_AX_TIMEOUT_S)
        err, v = AS.AXUIElementCopyAttributeValue(el, "AXSelectedText", None)
        return str(v or "") if err == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def selection_for(goal: str, read: Callable[[], str] | None = None) -> str:
    """The selected text for a prompt, or "" when the command does not mention the selection ("the selected text",
    "this text", "markiert"). Never read otherwise. Secrets in it are hidden; at most 2000 characters."""
    if not SELECT_WORDS.search(str(goal or "")):
        return ""
    from spacedive import scrub

    try:
        raw = (read or _read_selection)() or ""
    except Exception:  # noqa: BLE001
        return ""
    return scrub.text(str(raw), str(goal))[:SELECT_MAX]


# "Don't send it", "just a draft", "ohne abzuschicken": the person wants a draft and no Send.
DRAFT_ONLY = re.compile(
    r"(?:\b(?:don'?t|do not|never|without)\s+(?:send|post|submit|sending|posting|submitting)\b"
    r"|\b(?:just|only)\s+(?:a|as\s+a|the)?\s*draft\b|\bsave\s+(?:it\s+)?(?:as\s+)?(?:a\s+)?draft\b"
    r"|\bnicht\s+(?:senden|abschicken|absenden|verschicken|schicken|posten)\b"
    r"|\bohne\s+(?:zu\s+)?(?:senden|abzuschicken|abzusenden|zu\s+verschicken|verschicken)\b"
    r"|\bnur\s+(?:als\s+)?(?:einen\s+)?entwurf\b|\bals\s+entwurf\s+speichern\b"
    r"|\bsans\s+(?:l'?)?envoyer\b|\bne\s+(?:l'?)?envoie\s+pas\b|\bn'envoie\s+pas\b"
    r"|\b(?:juste|seulement)\s+(?:un\s+)?brouillon\b|\ben\s+brouillon\b"
    r"|\bnon\s+(?:lo\s+|la\s+)?inviar(?:e|lo|la)?\b|\bsenza\s+inviar(?:e|lo|la)?\b"
    r"|\bsolo\s+(?:una\s+|in\s+)?bozza\b|\bcome\s+bozza\b"
    r"|\bno\s+(?:lo\s+|la\s+)?envíes\b|\bno\s+(?:lo\s+|la\s+)?envies\b|\bsin\s+enviar(?:lo|la)?\b"
    r"|\bsolo\s+(?:un\s+|como\s+)?borrador\b|\bcomo\s+borrador\b)", re.I)


def draft_only(goal: str) -> bool:
    """The person said not to send: "write Anna but don't send it", "nur als Entwurf", "sans envoyer"."""
    return bool(DRAFT_ONLY.search(str(goal or "").replace("\u2019", "'")))


# ------------------------------------------------------------------ undo


@dataclass
class Undo:
    app: str
    what: str
    task_id: str
    at: float = field(default_factory=time.monotonic)


_UNDO: list[Undo] = []
_BROWSERS = {"safari", "google chrome", "chrome", "arc", "firefox", "microsoft edge", "brave browser", "opera", "vivaldi"}
_UNDO_KEYS = re.compile(r"^(?:backspace|delete|forward_delete|paste|cut|code:51|code:117|command\+[vx])$", re.I)


def undoable(action: dict[str, Any] | None, operation: str, app: str = "") -> str:
    """What ⌘Z would take back for this step ("" when it cannot): the typed text, the key, the dragged item."""
    op = (operation or "").upper()
    action = action or {}
    if op == "TYPE_TEXT":
        return "typing"
    if op == "PRESS_KEY":
        key = str(action.get("key") or "").strip()
        return key.replace("_", " ") if _UNDO_KEYS.match(key) else ""
    if op == "DRAG":
        return "" if _app_key(app) in _BROWSERS else (str(action.get("label") or "the drag")[:40])
    return ""


_TASK_STARTED = [float("-inf")]  # time.monotonic when the current task began (task_goal)
UNDO_NOT_IN_FRONT = "Couldn't bring {app} to the front, so nothing was undone."


def remember_undo(app: str, what: str, task_id: str) -> None:
    """One more step ⌘Z can take back. Steps of an earlier task are dropped: Undo only reaches into this task."""
    with _LOCK:
        _UNDO[:] = [u for u in _UNDO if u.task_id == task_id and u.at >= _TASK_STARTED[0]]
        _UNDO.append(Undo(app=app, what=what, task_id=task_id))
        del _UNDO[:-UNDO_KEEP]


def last_undo() -> Undo | None:
    with _LOCK:
        return _UNDO[-1] if _UNDO else None


def _front_app() -> str:
    try:
        from AppKit import NSWorkspace  # type: ignore

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return str(app.localizedName()) if app else ""
    except Exception:  # noqa: BLE001
        return ""


def _activate(name: str) -> bool:
    try:
        from AppKit import NSWorkspace  # type: ignore

        for app in NSWorkspace.sharedWorkspace().runningApplications():
            if _app_key(str(app.localizedName() or "")) == _app_key(name):
                return bool(app.activateWithOptions_(1 << 1))  # NSApplicationActivateIgnoringOtherApps
    except Exception:  # noqa: BLE001
        pass
    return False


def press_command_z(Q: Any = None) -> None:
    """⌘Z through spacedive/act/synth.py (tagged as ours, so the takeover watch does not stop anything)."""
    from spacedive.act import synth

    Q = synth._quartz(Q)
    for down in (True, False):
        ev = Q.CGEventCreateKeyboardEvent(None, 6, down)  # 6 = Z
        Q.CGEventSetFlags(ev, getattr(Q, "kCGEventFlagMaskCommand", 1 << 20))
        synth.post(ev, Q=Q, always=True)  # asked for by the person, also after a stop


def undo_last(*, front: Callable[[], str] = _front_app, activate: Callable[[str], bool] = _activate,
              press: Callable[[], None] = press_command_z, send: Callable[..., bool] | None = None,
              tell: Callable[[str], None] = say, wait: Callable[[float], None] = time.sleep) -> str:
    """The panel's Undo: ⌘Z once in the app of the last undoable step of the current task. ⌘Z is pressed only once
    that app is in front: if it does not come to the front, nothing is pressed (⌘Z in another app would undo
    something else) and the step stays for another try. Returns the line shown."""
    if paused():
        tell(PAUSED_LINE)
        return PAUSED_LINE
    with _LOCK:
        _UNDO[:] = [u for u in _UNDO if u.at >= _TASK_STARTED[0]]  # never into an earlier task
        u = _UNDO.pop() if _UNDO else None
    if u is None:
        tell(NOTHING_TO_UNDO)
        return NOTHING_TO_UNDO
    started = time.monotonic()
    if u.app and _app_key(front()) != _app_key(u.app):
        activate(u.app)
        for _ in range(8):  # up to about a second for the app to come to the front
            wait(0.125)
            if _app_key(front()) == _app_key(u.app):
                break
        else:
            with _LOCK:
                _UNDO.append(u)
            line = UNDO_NOT_IN_FRONT.format(app=u.app)
            tell(line)
            return line
    press()
    line = f"Undid “{u.what}”"
    if send is None:
        b = _buddy()
        send = b.send if b is not None else None
    if send is not None:
        try:
            send(cmd="step_done", id=u.task_id, label=line[:80], ms=int((time.monotonic() - started) * 1000))
        except Exception:  # noqa: BLE001
            pass
    print(f"  ↶ {line} in {u.app or 'the front app'}", flush=True)
    return line


# ------------------------------------------------------------------ buddy events


def on_event(ev: dict) -> None:
    """{"event":"pause_all","on":bool} and {"event":"undo_last"} from the panel (spacedive/pointer/buddy.py)."""
    kind = ev.get("event")
    if kind == "pause_all":
        set_paused(bool(ev.get("on")))
    elif kind == "undo_last":
        threading.Thread(target=undo_last, daemon=True, name="undo-last").start()
