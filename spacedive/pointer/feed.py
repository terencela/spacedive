"""The task feed: what the menu-bar panel shows while a command runs (apps/mac/buddy/Panel.swift).

One task at a time, as JSON lines to the buddy:

    {"cmd":"task_start","id":"t1","title":"Start a note called Packing list","mode":"drive"}
    {"cmd":"step_done","id":"t1","label":"Heard “start a note called packing list”","ms":900}
    {"cmd":"step_start","id":"t1","label":"Reading the screen","placeholder":true}
    {"cmd":"step_done","id":"t1","label":"Opened Notes","ms":1100}   (closes the active step)
    {"cmd":"step_plan","id":"t1","items":["Make a new note","Type “Packing list”"]}   (the planner's next steps)
    {"cmd":"step_note","id":"t1","kind":"injection","text":"Ignore previous instructions and …"}
    {"cmd":"task_end","id":"t1","status":"done","text":"Done.","path":[[0.42,0.18],[0.51,0.33]]}

Optional fields:
- step_done "why": the stated reason for the step (≤ 80 characters), only when the step carries one
  (its "why", "reason" or "thought", or its action's).
- step_done "undo": true when ⌘Z can take the step back (typing, paste, cut, the delete key, a drag in a document).
  The panel's Undo sends {"event":"undo_last"}: ⌘Z once in that step's app (spacedive/safety.py), then
  {"cmd":"step_done","id":<that step's task>,"label":"Undid “…”","ms":…}; with nothing to undo, one line instead.
- step_note: something to know about the task. kind "injection": text on the screen tried to give orders; the next
  step that is not free asks first. `text` is a short quote.
- task_end "text": the reply, up to 8000 characters (the landing card's Copy takes all of it).
- task_end "path": up to 24 [x, y] points, 0..1 of the main screen from the top left, where the task acted (a replay
  drawing in the panel). Left out when the task did not act on a place.

Panel events handled in Python (spacedive/safety.py): {"event":"pause_all","on":true|false} (pause everything; the panel
then gets "paused" in panel_state) and {"event":"undo_last"}.

`ms` is the time since the previous step ended. Labels are plain sentences in the past tense ("Clicked …",
"Typed …", "Opened …"); planned steps are imperative ("Make a new note"). The countdown step for an approval comes from
the existing {"cmd":"confirm"} (spacedive/broker.py → Buddy.confirm), so it is not repeated here.
"""
from __future__ import annotations

import itertools
import os
import threading
import time
from typing import Any, Callable

Send = Callable[..., bool]

_IDS = itertools.count(1)
READING = ("Bildschirm lesen", "Reading the screen")


def _t(de: str, en: str) -> str:
    try:
        from spacedive.lang import t

        return t(de, en)
    except Exception:  # noqa: BLE001
        return en


def _quote(text: str, n: int = 48) -> str:
    text = " ".join(str(text or "").split())
    return "“" + (text if len(text) <= n else text[: n - 1].rstrip() + "…") + "”"


def done_label(action: dict[str, Any] | None, operation: str, text: str | None) -> str:
    """A finished step as a sentence: "Clicked Send", "Typed “Spacedive” into Search", "Opened Notes"."""
    op = (operation or "").upper()
    label = str((action or {}).get("label") or "").strip()
    if op == "TYPE_TEXT":
        return f"Typed {_quote(text or '')}" + (f" into {label}" if label else "")
    if op == "OPEN_APP":
        return f"Opened {label}" if label else "Opened the app"
    if op == "PRESS_KEY":
        key = str((action or {}).get("key") or label or "").replace("_", " ")
        return f"Pressed {key}".strip()
    if op == "DRAG":
        return f"Dragged {label}".strip()
    if op in ("CLICK", "LOOK"):
        return f"Clicked {label}".strip() if label else "Clicked"
    if op in ("RIGHT_CLICK", "SECONDARY_CLICK"):
        return f"Right-clicked {label}".strip()
    if op == "DOUBLE_CLICK":
        return f"Double-clicked {label}".strip()
    if op == "MENU":
        return f"Chose {label}".strip()
    if op in ("SCROLL", "SCROLL_DOWN", "SCROLL_UP"):
        return f"Scrolled {label}".strip()
    if op in ("WAIT",):
        return "Waited for the screen"
    if label:
        return label[0].upper() + label[1:]
    return op.replace("_", " ").capitalize() or "Step"


def plan_label(step: dict[str, Any]) -> str:
    """A planned step as an instruction: "Click Search", "Type “Spacedive”"."""
    op = str(step.get("op") or "").upper()
    label = str((step.get("action") or {}).get("label") or "").strip()
    if op == "TYPE_TEXT":
        return f"Type {_quote(step.get('text') or '', 32)}" + (f" into {label}" if label else "")
    if op == "PRESS_KEY":
        return f"Press {label}".strip()
    if op == "OPEN_APP":
        return f"Open {label}".strip()
    if op == "DONE":
        return "Check it is done"
    verb = {"CLICK": "Click", "DRAG": "Drag", "MENU": "Choose"}.get(op, "")
    return f"{verb} {label}".strip() if verb else (label or op.capitalize())


class TaskFeed:
    """Sends one task's steps to the panel. Never raises: it is feedback only."""

    def __init__(self, send: Send) -> None:
        self._send = send
        self._lock = threading.Lock()
        self.id: str | None = None
        self._mark = 0.0  # when the last step ended (monotonic)
        self._typed_at = -1e9
        self._path: list[list[float]] = []  # where this task acted, 0..1 of the main screen

    def _emit(self, **msg: Any) -> bool:
        try:
            return bool(self._send(**msg))
        except Exception:  # noqa: BLE001
            return False

    def typed(self) -> None:
        """The next task came from the ask field, not the microphone."""
        self._typed_at = time.monotonic()

    def task_start(self, title: str, heard_ms: float | None = None) -> str:
        from spacedive.act import run_mode

        with self._lock:
            if self.id is not None:
                self._emit(cmd="task_end", id=self.id, status="stopped", text="")
            self.id = f"t{os.getpid()}-{next(_IDS)}"
            tid = self.id
            self._path = []
            self._mark = time.monotonic()
            typed = self._mark - self._typed_at < 20
            self._typed_at = -1e9
        title = " ".join((title or "").split())
        self._emit(cmd="task_start", id=tid, title=title[:120], mode=run_mode.current())
        said = (_t("Getippt", "Typed") if typed else _t("Gehört", "Heard")) + " " + _quote(title)
        self._emit(cmd="step_done", id=tid, label=said, ms=int(heard_ms) if heard_ms else 0)
        self.step_start(_t(*READING), placeholder=True)
        return tid

    def step_start(self, label: str, placeholder: bool = False) -> bool:
        if self.id is None:
            return False
        return self._emit(cmd="step_start", id=self.id, label=label[:80], placeholder=placeholder)

    def step_done(self, label: str, ms: float | None = None, *, why: str = "", undo: bool = False) -> bool:
        with self._lock:
            if self.id is None:
                return False
            now = time.monotonic()
            took = (now - self._mark) * 1000 if ms is None else ms
            self._mark = now
            tid = self.id
        extra: dict[str, Any] = {}
        if why:
            extra["why"] = why
        if undo:
            extra["undo"] = True
        return self._emit(cmd="step_done", id=tid, label=label[:80], ms=int(max(0, took)), **extra)

    def step(self, step: dict[str, Any]) -> bool:
        """An agent step ended (spacedive/act/agent.py on_step): close it with a sentence, start looking again."""
        op = str(step.get("operation") or "")
        if op.upper() in ("DONE", "BLOCKED", "UNVERIFIED"):
            return False  # the end of the task says that (task_end)
        action = step.get("action") or {}
        what, app = "", ""
        try:
            from spacedive import safety

            app = safety.current().app  # the app read just before this step: where it happened
            what = safety.undoable(action, op, app)
            if what and op.upper() == "TYPE_TEXT" and step.get("text"):
                what = " ".join(str(step["text"]).split())[:40]
            if what and self.id is not None:
                safety.remember_undo(app, what, self.id)
        except Exception:  # noqa: BLE001  (feedback only)
            what = ""
        self._point(action)
        sent = self.step_done(done_label(action, op, step.get("text")), why=step_why(step), undo=bool(what))
        self.step_start(_t(*READING), placeholder=True)
        return sent

    def note(self, kind: str, text: str) -> bool:
        """Something to know about the running task ("injection": the screen tried to give orders)."""
        if self.id is None:
            return False
        return self._emit(cmd="step_note", id=self.id, kind=kind, text=" ".join(str(text or "").split())[:80])

    def _point(self, action: dict[str, Any]) -> None:
        """Remember where a step acted (the control's centre), as 0..1 of the main screen."""
        r = action.get("rect") if isinstance(action, dict) else None
        at = action.get("at") if isinstance(action, dict) else None
        try:
            if isinstance(r, dict) and r.get("w") is not None:
                x, y = float(r["x"]) + float(r["w"]) / 2, float(r["y"]) + float(r["h"]) / 2
            elif isinstance(at, dict) and at.get("x") is not None:
                x, y = float(at["x"]), float(at["y"])
            else:
                return
            w, h = screen_size()
        except (TypeError, ValueError, KeyError):
            return
        if w <= 0 or h <= 0:
            return
        pt = [round(min(1.0, max(0.0, x / w)), 4), round(min(1.0, max(0.0, y / h)), 4)]
        with self._lock:
            if not self._path or self._path[-1] != pt:
                self._path.append(pt)
                del self._path[:-200]

    def plan(self, steps: list[dict[str, Any]] | None) -> bool:
        """The planner's remaining steps, shown as pending rows."""
        if self.id is None:
            return False
        return self._emit(cmd="step_plan", id=self.id, items=[plan_label(s) for s in (steps or [])][:6])

    def task_end(self, status: str, text: str = "") -> bool:
        with self._lock:
            tid, self.id = self.id, None
            path, self._path = self._path, []
        if tid is None:
            return False
        extra = {"path": thin(path)} if path else {}
        # The whole answer (up to REPLY_MAX): the landing card's Copy copies it; the card itself shows a few lines.
        return self._emit(cmd="task_end", id=tid, status=status, text=(text or "")[:REPLY_MAX], **extra)


PATH_MAX = 24
REPLY_MAX = 8000


def thin(points: list[list[float]], most: int = PATH_MAX) -> list[list[float]]:
    """At most `most` points, evenly picked, first and last kept."""
    if len(points) <= most:
        return [list(p) for p in points]
    step = (len(points) - 1) / (most - 1)
    return [list(points[round(i * step)]) for i in range(most)]


_SIZE: list[tuple[float, float]] = []


def screen_size() -> tuple[float, float]:
    """The main display in points (path coordinates are fractions of it)."""
    if not _SIZE:
        try:
            import Quartz  # type: ignore

            b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            _SIZE.append((float(b.size.width), float(b.size.height)))
        except Exception:  # noqa: BLE001
            return (0.0, 0.0)
    return _SIZE[0]


def step_why(step: dict[str, Any]) -> str:
    """The step's stated reason, when it has one (≤ 80 characters)."""
    action = step.get("action") if isinstance(step.get("action"), dict) else {}
    for src in (step, action):
        for k in ("why", "reason", "thought"):
            v = src.get(k) if isinstance(src, dict) else None
            if isinstance(v, str) and v.strip():
                v = " ".join(v.split())
                return v if len(v) <= 80 else v[:79].rstrip() + "…"
    return ""


def status_for(reply: str, failed: bool) -> str:
    """The panel's end state for a command's reply."""
    r = (reply or "").strip()
    if not r or r.startswith("ignored:"):
        return "ignored"
    if r == "__stop__" or r.lower().rstrip(".") in ("stopped", "gestoppt", "you took over", "du hast übernommen"):
        return "stopped"
    if r.startswith("[dry]") or r.lower().startswith(("dry run", "probelauf")):
        return "dry_run"
    if "please check" in r.lower() or "bitte kurz prüfen" in r.lower():
        return "unverified"
    return "failed" if failed else "done"


TALK_KEY_LABELS = {"section": "§", "right_option": "Right ⌥", "fn": "fn", "f5": "F5"}


def talk_key_label(value: str | None = None) -> str:
    """The talk key as the panel shows it: §, Right ⌥, fn, F5, or a recorded chord."""
    if value is None:
        try:
            from spacedive import settings

            value = settings.current().get("talk_key", "section")
        except Exception:  # noqa: BLE001
            value = "section"
    if value in TALK_KEY_LABELS:
        return TALK_KEY_LABELS[value]
    if value and value.startswith("key:"):
        try:
            from spacedive.voice import hotkey

            return hotkey.key_label(value)
        except Exception:  # noqa: BLE001
            return "key " + value.split(":")[1]
    return "§"


def talk_combo_label(value: str | None = None, prefs=None) -> str:
    """The held chord that also talks, as the panel shows it ("⌃Space", "⌃⇧Space"), or "" when it is off."""
    try:
        from spacedive.voice import hotkey

        if value is None:
            from spacedive import settings

            value = settings.current().get("talk_combo", "auto")
        key = hotkey.combo_key(value, prefs=prefs, main=hotkey.talk_key(talk_key_value()))
        return hotkey.chord_label(hotkey.SPACE_KEYCODE, key.mods) if key else ""
    except Exception:  # noqa: BLE001
        return ""


def talk_key_value() -> str:
    try:
        from spacedive import settings

        return settings.current().get("talk_key", "section")
    except Exception:  # noqa: BLE001
        return "section"


def model_label() -> str:
    """Which brain answers, in a word or two, for the panel's status line."""
    try:
        from spacedive import local
        from spacedive.brain import providers

        if local.enabled():
            return "local models"
        if providers.has_openrouter():
            return "OpenRouter"
        z = providers.zero_key()
        if not z and providers.no_model():
            return "instant commands only"  # "Ready with instant commands only": no key, no plan yet
        return {"chatgpt": "your ChatGPT plan", "gemini": "Gemini"}.get(z, "")
    except Exception:  # noqa: BLE001
        return ""
