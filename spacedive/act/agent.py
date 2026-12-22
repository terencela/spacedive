"""The complete desktop agent loop. Typed choices, observable state, bounded execution.

Loop: observe → one Spacedive request (operation + speculative targets)
→ consume the matching target → execute against a code-owned AX node → log → observe.

    uv run spacedive-agent --goal "open notes and write buy milk"
    uv run spacedive-agent --goal "..." --choose      # pause before each execution
"""
from __future__ import annotations

import argparse
import base64
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx

from spacedive import broker, lang
from spacedive.act import once, reach, task_scope
from spacedive.brain.costs import run_costs, usd
from spacedive.brain.policy import DRAG, LOOK, MENU, action_space, can_write, choose, field_context, field_text, whole_command
from spacedive.modes.questions import MAX_STEPS
from spacedive.see.desktop import Desktop, StaleScreen

STALE_STREAK_LIMIT = 4  # a screen that never settles must not livelock benign, non-element actions
WATCH_REDECIDE = 2  # at most this many fresh decisions per step when the screen changes while deciding (spacedive/see/watch.py)
LOOP_KINDS = ("click", "menu", "fill", "right_click", "double_click")  # used twice on one screen: not offered a third time
SAME_ACTION_FAILURES = 3  # the same choice rejected this many times on an unchanged screen stops the run
BLOCKED_MIN_CONFIDENCE = 0.3  # a hesitant BLOCKED waits first (at most BLOCKED_GRACE times)
BLOCKED_GRACE = 2
VISION_MAX = 6  # screenshot lookups per run (AUTODO_VISION); each costs one Spacedive 1.14 image request
FEEDBACK_KEEP = 6  # last lines of feedback the decision sees (failed steps, unexpected changes, the done check)
REPLAN = "Something on the screen moved without us. Look at the new picture and plan from there."
CHOICE_RETRIES = 2  # an answer the model gave that could not be read is asked again this often (nothing ran yet)
CHOICE_RETRY_WAIT_S = (0.5, 1.0)
CHOICE_RETRY_NOTE = "Your last answer could not be read. Answer only in the form asked for, with one of the listed ids."
UNREADABLE_REASON = "Stopped: the model's reply could not be read, three times. Try again or pick another model."
SEESAW_REASON = "Stopped: going back and forth between two steps."
# Errors that mean the model's reply could not be read (not a refusal, not a network or key problem).
_UNREADABLE = re.compile(r"Invalid TypeSafe|no valid choice|JSONDecodeError|invalid json|XML syntax error|"
                         r"tool call parsing failed|could not be parsed", re.I)


class TaskStopped(ValueError):
    """The task stopped for a reason the person should hear (the message is one plain sentence)."""


def unreadable_reply(e: BaseException) -> bool:
    """True when `e` says the model's answer could not be read, so asking once more may help."""
    import json

    from spacedive import local

    if isinstance(e, local.LocalDecisionError) and "no valid choice" not in str(e):
        return False  # "local mode cannot answer this" stays a stop
    return isinstance(e, json.JSONDecodeError) or (isinstance(e, (ValueError, RuntimeError))
                                                    and bool(_UNREADABLE.search(str(e))))


# "click Downloads", "please press the Share button", "klick auf Senden": one whole request naming one control.
_CLICK_ASK = re.compile(
    r"^\s*(?:(?:please|bitte)\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:click|press|tap|hit|select|klick|klicke|"
    r"drück|drücke|tippe)\s+(?:on\s+|auf\s+)?(?:the\s+|den\s+|die\s+|das\s+)?(?P<name>.+?)"
    r"(?:\s+(?:button|tab|link|checkbox|menu|item|knopf|taste|schaltfläche|reiter))?(?:\s+(?:please|bitte))?\s*[.!?]?\s*$",
    re.I)
_CLICK_NOT = re.compile(r"\b(?:and|or|then|not|never|unless|if|except|instead|but|without|before|after|when|while|"
                        r"first|second|third|last|next|every|all|und|oder|dann|nicht|zweite|letzte)\b", re.I)


def exact_label(goal: str, actions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one clickable control whose name is exactly the control the goal names, or None (no such request, no such
    control, or two or more of them: the model decides which)."""
    m = _CLICK_ASK.match(goal or "")
    if not m or len(goal) > 120 or "\n" in goal:
        return None
    name = " ".join(m.group("name").split()).strip("\"'“”„«»")
    if not name or len(name.split()) > 6 or _CLICK_NOT.search(name):
        return None

    def norm(s: str) -> str:
        return " ".join(str(s or "").split()).casefold()

    want = norm(name)
    hits = [a for a in actions if a.get("kind") == "click" and a.get("node") is not None
            and not a.get("disabled") and a.get("enabled", True) is not False and norm(a.get("label")) == want]
    nodes = {a.get("node") for a in hits}
    return hits[0] if len(hits) == 1 and len(nodes) == 1 else None


def seesaw(history: list[dict[str, Any]]) -> bool:
    """The last four steps went A, B, A, B (two different steps taking turns) and none of them changed the screen."""
    last = history[-4:]
    if len(last) < 4 or any(h.get("kind") in ("wait", "verify") or h.get("screen_changed") is True for h in last):
        return False
    k = [(h.get("action"), h.get("kind"), h.get("text"), h.get("operation")) for h in last]
    return k[0] == k[2] and k[1] == k[3] and k[0] != k[1]

def _second_look_ok() -> bool:
    """A second, image-chat look when Spacedive's box finds nothing: an OpenRouter key, a Gemini key or the ChatGPT plan
    (spacedive/brain/providers.py); SPACEDIVE_SECOND_LOOK=0 turns it off."""
    import os

    if (os.environ.get("SPACEDIVE_SECOND_LOOK") or "1").strip().lower() in ("0", "off", "no", "false"):
        return False
    from spacedive.brain import providers

    return bool(os.environ.get("OPENROUTER_API_KEY") or os.environ.get("TEXT_MODEL_API_KEY")
                or providers.for_purpose("second_look"))


_BULK_ACT = re.compile(r"\b(archiv\w*|delete|löschen|loeschen|trash|papierkorb|move|verschieb\w*|spam|mark|markier\w*|"
                       r"label|remove|entfernen|mute|unsubscribe|abbestellen)\b", re.I)
_SELECT_ALL = re.compile(r"select all|alle auswählen|alle markieren|\bcmd\+a\b|⌘a|command\+a", re.I)


def _bulk_detail(label: str, screen: dict[str, Any], history: list[dict[str, Any]]) -> str:
    """An archive/delete/move on MANY items always asks, even when such actions run by themselves: a wrong search
    or "select all" must never silently archive a whole inbox. Returns what the question shows, or ""."""
    if not _BULK_ACT.search(label or ""):
        return ""
    ticked = sum(1 for a in screen.get("actions") or []
                 if str(a.get("role", "")).lower() in ("checkbox", "axcheckbox") and str(a.get("value", "")).lower() in ("1", "true", "on"))
    selected_all = any(_SELECT_ALL.search(f"{h.get('action', '')} {h.get('choice', '')}") for h in history)
    if selected_all:
        return f"applies to everything selected (select all, {ticked} ticked)" if ticked else "applies to everything selected (select all)"
    if ticked >= 3:
        return f"applies to {ticked} selected items"
    return ""


EARLY_KINDS = ("click", "fill", "key", "menu", "drag", "double_click", "right_click", "open_app")  # steps that change things
EDIT_SKIP_ROLES = {"button", "link", "checkbox", "radiobutton", "switch", "toggle", "menuitem", "menubaritem", "menubutton",
                   "tab", "popupbutton", "disclosuretriangle", "combobox"}


def _fly_ahead(b: Any, action: dict[str, Any], verb: str) -> None:
    """Start the pointer's flight to the step's target before the safety check answers (feedback only: nothing is
    pressed until the step is allowed). Buddies without it (older builds, test doubles) simply fly later."""
    fly = getattr(type(b), "fly_ahead", None)
    if fly is not None:
        try:
            fly(b, action, verb)
        except Exception:  # noqa: BLE001  (the pointer is feedback; it never stops a step)
            pass


def _call_off(b: Any) -> None:
    off = getattr(type(b), "call_off", None)
    if off is not None:
        try:
            off(b)
        except Exception:  # noqa: BLE001
            pass


def _with_named_keys(screen: Any, goal: str) -> Any:
    """A shortcut the goal names ("with command K") is offered as a key on every screen (spacedive/act/named_keys.py)."""
    from spacedive.act import named_keys

    combo = named_keys.find(goal or "")
    if combo is None or not isinstance(screen, dict) or "actions" not in screen:
        return screen
    key = named_keys.action(combo)
    if any(a.get("id") == key["id"] for a in screen["actions"]):
        return screen
    return {**screen, "actions": [*screen["actions"], key]}


CANVAS_SHARE = 0.25  # a clicked element bigger than this share of the screen is a canvas, not a button


def _is_canvas(action: dict[str, Any], screen: dict[str, Any]) -> bool:
    """True when the chosen click target covers more than CANVAS_SHARE of the screen (canvas, game board, video)."""
    r, view = action.get("rect"), screen.get("view")
    if action.get("kind") != "click" or action.get("source") == "vision" or not r or not view:
        return False
    area = float(view.get("w") or 0) * float(view.get("h") or 0)
    return area > 0 and (float(r.get("w") or 0) * float(r.get("h") or 0)) / area > CANVAS_SHARE




def _value_landed(screen: dict[str, Any], action: dict[str, Any], text: str | None) -> bool:
    """After typing: does the observed field now hold the text? Batched follow-ups run only if it does."""
    if text is None:
        return False
    field = next((a for a in screen["actions"] if a["kind"] == "fill" and a.get("node") == action.get("node")), None)
    if field is None:
        return False
    value = " ".join(str(field.get("value") or "").split())
    want = " ".join(text.split())
    if value and set(value) <= {"•", "●"}:  # secure field: only the length is visible
        return len(value) == len(text)
    return bool(want) and (value == want or want in value)



SLOW_AFTER_S = 4.0  # a decision taking longer than this tells the person why nothing moves


class slow_notice:
    """While the model takes long, a quiet caption says so once ("Still thinking, the connection is slow"); it goes
    when the answer comes. Never raises."""

    def __init__(self, after: float | None = None, show: Callable[[str], Any] | None = None) -> None:
        self.after = SLOW_AFTER_S if after is None else after
        self.show = show or _caption_slow
        self.timer: threading.Timer | None = None
        self.shown = False

    def _fire(self) -> None:
        self.shown = True
        try:
            from spacedive import lang

            self.show(lang.t("Ich denke noch nach, die Verbindung ist langsam …", "Still thinking, the connection is slow …"))
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "slow_notice":
        self.timer = threading.Timer(self.after, self._fire)
        self.timer.daemon = True
        self.timer.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self.timer is not None:
            self.timer.cancel()
        if self.shown:
            try:
                self.show("")
            except Exception:  # noqa: BLE001
                pass


def _caption_slow(text: str) -> None:
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            b.caption(text)
    except Exception:  # noqa: BLE001
        pass

MAX_STEPS_CEILING = 200  # --max-steps can raise the cap for one long task, never without a limit


def step_budget() -> int:
    """Most actions one task may take: `--max-steps N` (SPACEDIVE_MAX_STEPS), else MAX_STEPS. A value that is not
    a whole number from 1 to MAX_STEPS_CEILING keeps the default."""
    raw = (os.environ.get("SPACEDIVE_MAX_STEPS") or "").strip()
    try:
        n = int(raw)
    except ValueError:
        return MAX_STEPS
    return n if 1 <= n <= MAX_STEPS_CEILING else MAX_STEPS


def _focus(app: str) -> bool:
    from spacedive.act import actions

    return bool(actions.focus_app(app, timeout=3.0))


BRING_BACK: Callable[[str], bool] = _focus  # --app: brings the task's app to the front (tests swap it)


class Agent:
    def __init__(
        self,
        goals: str | list[str],
        *,
        desktop: Desktop | None = None,
        record_dir: str | Path | None = None,
        screenshots: bool = False,
        on_step: Callable[[dict[str, Any]], None] | None = None,
        text_model: bool | None = None,
        display: str | None = None,
    ) -> None:
        task = goals.strip() if isinstance(goals, str) else "\n".join(goals).strip()
        if not task:
            raise ValueError("Supply a task")
        self.pending_text: tuple[dict, str, dict | None] | None = None
        self.desktop = desktop or Desktop(display=display)
        self.record_dir = Path(record_dir) if record_dir else None
        self.screenshots = screenshots or bool(record_dir)
        self.on_step = on_step
        self.on_plan: Callable[[list[dict[str, Any]]], None] | None = None  # the planner's steps left (menu-bar panel)
        self.text_model = text_model
        from spacedive.brain import vision

        self.locate = vision.locate  # AUTODO_VISION: screenshot → Spacedive 1.14 box when the AX tree lacks the target
        self.vision_tries = 0
        self.vision_seen: set[str] = set()
        self.cancel = threading.Event()
        from spacedive import control

        control.register(self)  # menu bar «Stop task» / Control-Option-Esc sets self.cancel
        self.drag_tried = False
        self.keys_tried = False  # a shortcut the user named ("with command K") is pressed first, once
        self.select_tried = False
        self.click_tried = False  # "click Downloads" with one control of that name: clicked without a model call, once
        self.stale_streak = 0
        self.blocked_grace = 0
        self.last_decision: dict[str, Any] | None = None   # reused, free of charge, while the screen is unchanged
        self.ran = once.Ledger()  # decision ids that already acted: a retry never acts twice
        self.failures: tuple[str, int] = ("", 0)            # (fingerprint+choice, consecutive stale rejections)
        self.goal_text = task
        self.max_steps = step_budget()  # --max-steps: a smaller cap for this task
        self.max_seconds = task_scope.time_budget()  # --max-seconds: no step starts after this (0 = no limit)
        self.deadline = time.monotonic() + self.max_seconds if self.max_seconds > 0 else None
        self.app_scope = task_scope.app_scope()  # --app: every step acts in this app
        screen = self._observe()
        from spacedive import prep

        seed = prep.seed_for(task, screen)
        if seed is not None:
            # Decided while the user was still speaking, for this exact goal on this exact screen: no new request.
            self.last_decision = {"fingerprint": screen["fingerprint"], "history_len": 0, "decision": seed}
            print(f"  ⚡ first decision prepared: {seed.get('operation')} {seed.get('target')}", flush=True)
        self.state: dict[str, Any] = dict(
            goal=task,
            screen=screen,
            decision=None,
            history=[],
            status="ready",
            decisions=[],
            text_calls=[],
            elapsed_ms=0,
            started_at=None,
            record=bool(self.record_dir),
        )
        from spacedive import amend

        amend.attach(self)  # what the user says while this runs becomes a correction of this goal
        if self.record_dir:
            self.record_dir.mkdir(parents=True, exist_ok=True)
            (self.record_dir / "000000.jpg").write_bytes(base64.b64decode(screen.get("screenshot", "")))

    # -------------------------------------------------------------- state

    def _ran(self) -> once.Ledger:
        """Decision ids that already acted (made on first use, also for agents built without __init__)."""
        if getattr(self, "ran", None) is None:
            self.ran = once.Ledger()
        return self.ran

    def snapshot(self) -> dict[str, Any]:
        return {**self.state, "elements": action_space(self.state["screen"]["actions"])[0]}

    def _budget(self) -> int:
        """This task's action cap (agents built without __init__ in tests keep the default)."""
        return getattr(self, "max_steps", None) or MAX_STEPS

    def _elapsed(self) -> int:
        return round((time.perf_counter() - self.state["started_at"]) * 1000) if self.state["started_at"] else 0

    # -------------------------------------------------------------- commands

    def command(self, name: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        state = self.state
        if name == "tick":
            try:
                self.command("predict", {})
                return self.command("act", {"fingerprint": state["screen"]["fingerprint"]})
            except StaleScreen as stale:
                self.stale(stale)
                return self.snapshot()
        elif name == "predict":
            if state["started_at"] is None:
                state["started_at"] = time.perf_counter()
            if self.cancel.is_set():
                state["status"] = "blocked"
                raise ValueError("Cancelled")
            from spacedive import amend

            if amend.apply(self):
                self.drag_tried = False  # a corrected goal may be a different drag
                self._drop_plan("the goal was corrected")
            self._check_time()
            if not self.desktop.fresh(state["screen"]):
                state["screen"] = self._observe()
            self._keep_in_app()
            state["decision"] = None
            if state["status"] in {"done", "blocked", "unverified"}:
                raise ValueError("This run has stopped. Start a fresh one.")
            if len(state["decisions"]) >= self._budget() * 2:
                raise ValueError("Reached the model-call budget")
            direct = (self._direct_select(state["screen"]) or self._direct_drag(state["screen"])
                      or self._direct_keys(state["screen"]) or self._direct_click(state["screen"]))
            if direct is not None:
                # "drag X to Y" / "move the crit to tomorrow": both ends found in the AX tree, no model call.
                state["decision"] = direct
                state["decisions"].append({**direct, "fingerprint": state["screen"]["fingerprint"], "elapsed_ms": self._elapsed()})
                state["status"] = "predicted"
                return self.snapshot()
            if getattr(self, "force_look", False):
                # Loop breaker: the same kind of step kept changing nothing. Next strategy: look at the screen once.
                self.force_look = False
                state["decision"] = {"choice": LOOK, "operation": LOOK, "target": None, "confidence": 0.5, "probabilities": {LOOK: 1.0},
                                     "latency_ms": 0, "usage": {}, "selected_text": None, "batch": [], "after_blocked": True,
                                     "model": "code:loop-breaker"}
                state["decisions"].append({**state["decision"], "fingerprint": state["screen"]["fingerprint"], "elapsed_ms": self._elapsed()})
                state["status"] = "predicted"
                return self.snapshot()
            planned = self._plan_next(state["screen"])
            if planned is None and self._plan_long():
                planned = self._make_plan(state["screen"], "long task")
            if planned is not None:
                # The next step of a plan, checked against this fresh screen (same window, element still there).
                state["decision"] = planned
                state["decisions"].append({**planned, "fingerprint": state["screen"]["fingerprint"], "elapsed_ms": self._elapsed()})
                state["status"] = "predicted"
                return self.snapshot()
            cached = self.last_decision
            if cached and cached["fingerprint"] == state["screen"]["fingerprint"] and cached["history_len"] == len(state["history"]):
                # Same screen, nothing executed since: the previous answer still applies. No new request.
                state["decision"] = cached["decision"]
                state["status"] = "predicted"
                return self.snapshot()
            looked = state["screen"]["fingerprint"] in getattr(self, "vision_seen", set())
            extra = {"vision": False} if looked else {}  # this screen was already looked at: no second LOOK
            early = self._early_start(state["screen"])
            state["decision"] = self._choose(state["screen"], extra)
            for _ in range(WATCH_REDECIDE):
                # Watched while deciding: a dialog, a new window, another app, a menu or a finished page load came
                # after the screen was read. That decision is for a screen that is gone: read again, decide again now.
                news = self._screen_news(state["screen"])
                if news is None:
                    break
                print(f"  👁 {news.describe()}: deciding again", flush=True)
                self.feedback = [*getattr(self, "feedback", []), f"While deciding, {news.describe()}."][-FEEDBACK_KEEP:]
                state["screen"] = self._observe()
                self.watch_redecides = getattr(self, "watch_redecides", 0) + 1
                state["decision"] = self._choose(state["screen"], extra)
            done_p = self._early_done(early)
            if done_p is not None:  # the screen already shows the whole task done: this decision never runs
                state["decision"] = {**state["decision"], "choice": "DONE", "operation": "DONE", "target": None,
                                     "early_done": done_p, "probabilities": {"DONE": done_p}}
            if done_p is None and self._plan_unsure(state["decision"], state["screen"]):
                # Spacedive is unsure of this step: one planner call; its first step replaces the unsure choice.
                state["decisions"].append({**{k: v for k, v in state["decision"].items() if k != "request"},
                                           "fingerprint": state["screen"]["fingerprint"], "elapsed_ms": self._elapsed(),
                                           "replaced_by_plan": True})
                planned = self._make_plan(state["screen"], "the next step is unsure")
                if planned is not None:
                    state["decision"] = planned
                    self.last_decision = None
                    state["decisions"].append({**planned, "fingerprint": state["screen"]["fingerprint"], "elapsed_ms": self._elapsed()})
                    state["status"] = "predicted"
                    return self.snapshot()
                state["decisions"].pop()
            self.last_decision = {"fingerprint": state["screen"]["fingerprint"], "history_len": len(state["history"]), "decision": state["decision"]}
            state["decisions"].append(
                {
                    **{k: v for k, v in state["decision"].items() if k != "request"},
                    "fingerprint": state["screen"]["fingerprint"],
                    "elapsed_ms": self._elapsed(),
                }
            )
            state["status"] = "predicted"
        elif name == "act":
            decision, screen = state["decision"], state["screen"]
            if not decision or body.get("fingerprint") != screen["fingerprint"]:
                raise ValueError("Observe and choose before acting")
            # Consume once, before any mutation or model call. A retry cannot double-click.
            state["decision"] = None
            # Each decision runs once (spacedive/act/once.py): the same decision object reused after a failed read or a
            # retried act is a repeat and sends nothing. The loop decides again on the screen as it is now.
            aid = decision.setdefault("aid", once.new_id("d"))
            self.acting_aid = aid
            if decision.get("choice") not in ("DONE", "BLOCKED") and not self._ran().take(aid):
                print(f"  · step {aid} already ran once: not repeated, deciding again", flush=True)
                self.last_decision = None
                state["status"] = "ready"
                return self.snapshot()
            selected = decision["choice"]
            if selected == "BLOCKED" and decision["confidence"] < BLOCKED_MIN_CONFIDENCE and self.blocked_grace < BLOCKED_GRACE:
                wait = next((a for a in screen["actions"] if a["id"] == "wait"), None)
                if wait is not None:
                    self.blocked_grace += 1
                    selected = "wait"
                    decision = {**decision, "choice": "wait", "operation": "WAIT", "target": None,
                                "probabilities": {"wait": decision["probabilities"].get("BLOCKED", 0.0)}}
            from spacedive import amend

            if selected == "DONE":
                if amend.waiting(self):  # the user just changed the request: not done yet
                    state["status"] = "ready"
                    return self.snapshot()
                n = len(state["history"])
                if n and getattr(self, "unmoved_step", -1) == n and getattr(self, "doubted_step", -1) != n:
                    # The last click or Return changed nothing on the screen: its DONE is not taken at once. The
                    # next decision reads why (the note in feedback) and looks again; a second DONE goes to the check.
                    self.doubted_step = n
                    self.last_decision = None
                    state["status"] = "ready"
                    print("  · done right after a step that changed nothing: looking again", flush=True)
                    return self.snapshot()
            if selected in {"DONE", "BLOCKED"}:
                if self.stale_streak < STALE_STREAK_LIMIT and not self.desktop.fresh(screen):
                    state["status"] = "ready"
                    raise StaleScreen("Screen changed since the decision. Choose again.")
                if selected == "BLOCKED" and self._vision_fallback_ok(screen):
                    # The control may simply be missing from the AX tree (canvas, game, Electron): look once.
                    selected = LOOK
                    decision = {**decision, "choice": LOOK, "operation": LOOK, "target": None, "after_blocked": True,
                                "probabilities": {LOOK: decision["probabilities"].get("BLOCKED", 0.0)}}
                else:
                    if selected == "DONE" and not decision.get("early_done") and not self._verified(screen):
                        return self.snapshot()
                    if selected == "DONE" and not amend.close_if_idle(self):
                        state["status"] = "ready"  # a correction came in after the check above: not done yet
                        return self.snapshot()
                    state["status"] = "done" if selected == "DONE" else "blocked"
                    if selected == "BLOCKED" and not state.get("last_error"):
                        state["last_error"] = self._missing_line(screen)
                    state["elapsed_ms"] = self._elapsed()
                    self._notify(None, selected)
                    return self.snapshot()
            if len(state["history"]) >= self._budget():
                state["status"] = "blocked"
                raise ValueError(f"Stopped at the {self._budget()}-action budget")
            self._check_time()  # deciding can take long: a step decided after the limit does not run
            why = self._scope_why(selected, decision, screen)
            if why:
                return self._scope_refused(selected, screen, why)
            if selected == LOOK:
                return self._look_and_click(decision, screen)
            if decision.get("operation") == DRAG:
                return self._drag(decision, screen)
            if decision.get("pointer"):
                return self._pointer(decision, screen)
            if decision.get("select"):
                return self._select(decision, screen)
            if decision.get("operation") == MENU:
                return self._menu(decision, screen)
            action = next(a for a in screen["actions"] if a["id"] == selected)
            kind = {"double": "double_click", "right": "right_click"}.get(str(decision.get("click_kind") or ""))
            if not kind and self._edit_again(action):
                kind = "double_click"  # clicked once already for "change … to 12": a cell or value opens with a double-click
            if kind and action["kind"] == "click" and action.get("source") != "vision" and action.get("node") is not None:
                verb = "Double-click" if kind == "double_click" else "Right-click"
                action = {**action, "kind": kind, "label": f"{verb} {action['label']}"}
            if _is_canvas(action, screen) and self._vision_fallback_ok(screen):
                # Spacedive picked a canvas/game/video surface as a whole: clicking its middle is a guess. Look instead.
                decision = {**decision, "choice": LOOK, "operation": LOOK, "target": None,
                            "probabilities": {LOOK: decision["probabilities"].get(selected, 0.0)}}
                return self._look_and_click(decision, screen)
            if action.get("source") == "vision":
                return self._vision_click(action, selected, decision, screen)
            if action["kind"] == "click" and action.get("appeared"):
                way = reach.via(action, getattr(self, "last_action", None))
                if way:
                    action = {**action, "via": way}
            text, helper = None, None
            if action["kind"] == "fill":
                if not self.desktop.fresh(screen, action):
                    raise StaleScreen("Screen changed before text generation. Choose again.")
                seen = self._seen_elsewhere(screen)
                context = field_context(state["goal"], action, screen, state["history"], seen)
                if decision.get("text_asked") and not (self.pending_text and self.pending_text[0] == context):
                    # The span was chosen before the field was known: choose again for THIS field (one Spacedive choice).
                    try:
                        from spacedive.brain.policy import pick_text

                        chosen, meta = pick_text(state["goal"], action, screen, state["history"], seen)
                        state["text_calls"].append({**meta, "field": action["label"], "value": chosen})
                        decision = {**decision, "selected_text": chosen}
                    except Exception as e:  # noqa: BLE001  (keep the first choice)
                        print(f"  · text pick skipped: {e}", flush=True)
                if self.pending_text and self.pending_text[0] == context:
                    _, text, helper = self.pending_text
                elif decision.get("selected_text") is not None and not (
                        whole_command(decision["selected_text"], self.state.get("base_goal") or state["goal"]) and can_write()):
                    # Spacedive picked an exact span of the goal ("Andrew", "Skydive"). Only the whole command itself is
                    # never typed: then the value is written from the screen (the list from the recipe) below.
                    text, helper = decision["selected_text"], {"model": "jev:select", "latency_ms": 0}
                else:
                    try:
                        text, helper = field_text(context)
                    except ValueError as e:  # no value to write: choose something else (click the field, a picker)
                        from spacedive import local

                        if isinstance(e, local.LocalDecisionError):
                            raise
                        return self._input_refused(action, screen, str(e))
                    self.pending_text = (context, text, helper)
                    state["text_calls"].append({**helper, "field": action["label"], "value": text})
            if action["kind"] == "fill" and action.get("subrole") == "SecureTextField" and (helper or {}).get("model") != "jev:select":
                # A password field only ever gets text the user said (a span of the goal), never model-written text.
                state["status"] = "blocked"
                state["last_error"] = "Passwords are typed only when you say them."
                self._notify(None, "BLOCKED")
                return self.snapshot()
            # Desktop.act checks freshness immediately before input, including after text generation.
            # A screen that never settles (live badges, tickers) may still be scrolled or waited on.
            force = action["kind"] in ("scroll", "wait") and self.stale_streak >= STALE_STREAK_LIMIT
            pointed = action["kind"] in ("click", "fill", "double_click", "right_click")
            verb = lang.t("Tippen", "Type") if action["kind"] == "fill" else lang.t("Klick", "Click")
            if pointed:
                from spacedive.pointer import buddy

                _fly_ahead(buddy.get(), action, verb)  # the pointer flies there while the safety check decides
            if not self._approved(action, selected, screen, text):
                if pointed:
                    _call_off(buddy.get())
                return self.snapshot()
            if pointed:
                buddy.get().fly_before_act(action, verb)  # waits only for what is left of the flight
            if action["kind"] == "fill":
                try:
                    self.desktop.goal_hint = state["goal"]  # typing decides insert vs. replace from the goal
                except AttributeError:
                    pass
            try:
                self.desktop.act(action, screen, text=text, force=force)
            except RuntimeError as e:
                if action["kind"] != "fill":
                    raise
                return self._input_refused(action, screen, str(e))  # a date picker or read-only field: click it instead
            self.pending_text = None
            self._executed(action, selected, decision, screen, text, helper)
            if action["kind"] == "fill" and decision.get("batch"):
                self._run_batch(decision, screen, action, text)
            self._update_status()
        else:
            raise ValueError("Unknown command")
        return self.snapshot()

    # -------------------------------------------------------------- execution helpers

    def _approved(self, action: dict[str, Any], selected: str, screen: dict[str, Any], text: str | None) -> bool:
        state = self.state
        label = str(action.get("label") or selected)
        bulk = _bulk_detail(label, screen, state.get("history") or [])
        keys = (action.get("key") or "", action.get("combo")) if action.get("kind") == "key" else None
        rows = screen.get("actions") or []
        row = next((r for r in rows if r.get("id") == action.get("id")), action)
        focus = next((r for r in rows if r.get("focused")), None) if action.get("kind") == "key" else None
        names = tuple(n for n in (row.get("names") or ()) if n)  # the control's other names (description, id)
        if keys is None and action.get("kind") in ("click", "double_click") and str(row.get("subrole") or "") == "CloseButton":
            keys = ("close_tab_or_window", None)  # the window's red button closes it like ⌘W: ask every time
        # Found only by pixels (no Accessibility node): a risky task asks before the click.
        blind = action.get("source") == "vision" or (action.get("kind") in ("click", "double_click", "right_click", "drag")
                                                     and "node" in action and action.get("node") is None)
        if broker.get().check(action["kind"], label, app=str(screen.get("app") or ""), detail=" ".join(x for x in (text, bulk) if x),
                              always_ask=bool(bulk), keys=keys, focus=focus, names=names,
                              dialog=str(screen.get("dialog") or ""), goal=str(state.get("goal") or ""), blind=blind,
                              where=" ".join(str(screen.get(k) or "") for k in ("title", "url")) if keys else "",
                              role=str(row.get("role") or "")):
            self.allowed_step = True  # until it ran: see `stale`
            return True
        state["status"] = "blocked"
        state["last_error"] = f"Not approved: {action.get('label') or selected}"
        state["elapsed_ms"] = self._elapsed()
        self._notify(None, "BLOCKED")
        return False

    def _executed(self, action: dict[str, Any], selected: str, decision: dict[str, Any], screen: dict[str, Any],
                  text: str | None, helper: dict[str, Any] | None, *, operation: str | None = None, batched: bool = False) -> None:
        """Record an executed action, then observe. A stale post-action observation must not erase the action."""
        self.allowed_step = False
        state = self.state
        self.stale_streak = 0
        self.failures = ("", 0)
        self.last_decision = None
        state["elapsed_ms"] = self._elapsed()
        operation = operation or decision["operation"]
        state["history"].append(
            {
                "step": len(state["history"]) + 1,
                "action": action["label"],
                "kind": action["kind"],
                "choice": selected,
                "probability": None if batched else decision["probabilities"].get(selected, 0.0),
                "confidence": decision["confidence"],
                "latency_ms": 0 if batched else decision["latency_ms"],
                "text": text,
                "text_helper": helper["model"] if helper else None,
                "text_latency_ms": helper["latency_ms"] if helper else 0,
                "operation": operation,
                "target": None if batched else decision["target"],
                "batched": batched,
                "screen_changed": None,
                "app": screen["app"],
                "from_app": screen["app"],
                "from_fp": screen.get("fingerprint"),
                "usage": {} if batched else decision["usage"],
                "executed_ms": self._elapsed(),
                "elapsed_ms": state["elapsed_ms"],
            }
        )
        self._notify(action, operation, text)
        from spacedive.act import moved
        from spacedive.see import screen as scr

        prior = moved.held()  # the picture the decision looked at, if one was taken (never captured here)
        scr.CACHE.invalidate()  # the next look re-captures only the window
        self.before_action, self.last_action = screen, action  # what a click opens is read against this screen
        state["screen"] = self._observe()
        state["elapsed_ms"] = self._elapsed()
        changed = state["screen"]["fingerprint"] != screen["fingerprint"]
        if not changed and action["kind"] in ("click", "key", "right_click", "double_click", "drag", "scroll"):
            # Canvas apps, maps and games change the picture while the Accessibility tree stays the same.
            changed = moved.after(prior)
        state["history"][-1].update(screen_changed=changed, app=state["screen"]["app"], elapsed_ms=state["elapsed_ms"])
        from spacedive.act import effect

        if not changed and effect.judged(action["kind"], str(action.get("key") or "")):
            # A click or a Return that changed nothing: the next decision is told, and a DONE right after it is not
            # taken on its word (spacedive/act/effect.py).
            self.feedback = [*getattr(self, "feedback", []),
                             effect.note(action["kind"], str(action.get("label") or ""), str(action.get("key") or ""))][-FEEDBACK_KEEP:]
            self.unmoved_step = len(state["history"])
        # Recovery: an action that changed nothing is not offered again until something changes.
        if changed:
            self.no_effect = set()
        elif action["kind"] in ("click", "key", "menu", "right_click", "double_click", "open_app", "fill"):
            self.no_effect = getattr(self, "no_effect", set()) | {reach.key(action["kind"], str(action.get("label")))}
        if state["record"]:
            (self.record_dir / f"{state['elapsed_ms']:06d}.jpg").write_bytes(  # type: ignore[operator]
                base64.b64decode(state["screen"].get("screenshot", ""))
            )

    def _choose(self, screen: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
        """The model's choice for this screen. Called before anything runs on it, so an answer that could not be read
        is asked again (at most CHOICE_RETRIES times, with a note), then the task stops with a plain reason. A passing
        server failure (429/5xx, a timeout, a dropped connection) is asked again too (`_blip_again`, bounded)."""
        from spacedive import local

        attempt = 0
        self._blips = {"blip": 0, "timeout": 0}
        while True:
            try:
                with slow_notice():
                    out = choose(self._decision_view(screen), self.state["goal"], self.state["history"],
                                 text_model=self.text_model, **extra)
            except (ValueError, RuntimeError, httpx.HTTPError) as e:
                if not unreadable_reply(e) and self._blip_again(e):
                    continue  # a busy or broken server for a moment: the same question once more (nothing ran yet)
                if not unreadable_reply(e) or self._stopped():
                    raise
                if attempt == CHOICE_RETRIES:
                    if isinstance(e, local.LocalDecisionError):
                        raise
                    raise TaskStopped(UNREADABLE_REASON) from e
                print(f"  ↻ the model's answer could not be read ({str(e)[:80]}): asking again", flush=True)
                if CHOICE_RETRY_NOTE not in getattr(self, "feedback", []):
                    self.feedback = [*getattr(self, "feedback", []), CHOICE_RETRY_NOTE][-FEEDBACK_KEEP:]
                if self.cancel.wait(CHOICE_RETRY_WAIT_S[min(attempt, len(CHOICE_RETRY_WAIT_S) - 1)]) or self._stopped():
                    raise
                attempt += 1
                continue
            self.feedback = [n for n in getattr(self, "feedback", []) if n != CHOICE_RETRY_NOTE]
            return out

    def _blip_again(self, e: BaseException) -> bool:
        """After a passing model failure (HTTP 429/5xx, a timeout, a dropped connection: spacedive/brain/blip.py), wait
        and ask again: at most blip.RETRIES times per decision, a timeout only blip.TIMEOUT_RETRIES times. Called
        before anything runs on this screen, so no step is ever done twice. False: give up and raise."""
        from spacedive.brain import blip

        how = blip.kind(e)
        if not how or self._stopped():
            return False
        tries = getattr(self, "_blips", None)
        if tries is None:
            tries = self._blips = {"blip": 0, "timeout": 0}
        n = tries["blip"] + tries["timeout"]
        if n >= blip.RETRIES or (how == "timeout" and tries["timeout"] >= blip.TIMEOUT_RETRIES):
            return False
        tries[how] += 1
        wait = blip.WAIT_S[min(n, len(blip.WAIT_S) - 1)]
        print(f"  ↻ the model service failed for a moment ({str(e)[:80]}): asking again in {wait:g} s", flush=True)
        return not (self.cancel.wait(wait) or self._stopped())

    def _hold_pictures(self) -> None:
        """Before a picture of the screen is taken for the model: while a password field cannot be hidden, wait (at
        most mask.HOLD_MAX_S, stop-aware), then stop with a plain reason (spacedive/see/mask.py)."""
        from spacedive.see import mask

        rects_of = getattr(self, "mask_rects", None)
        real = isinstance(self.desktop, Desktop) or isinstance(getattr(self.desktop, "_desktop", None), Desktop)
        if rects_of is None and not real:
            return  # a test or replay screen: there is no real password field to hide
        if mask.wait_unheld(self._stopped, rects_of=rects_of):
            return
        if self._stopped():
            raise TaskStopped("Cancelled")
        self.state["status"] = "blocked"
        raise TaskStopped(mask.HELD_REASON)

    def _decision_view(self, screen: dict[str, Any]) -> dict[str, Any]:
        """The screen as the decision sees it: minus actions that just did nothing, plus what other apps showed."""
        avoid = set(getattr(self, "no_effect", set()))
        hist = self.state["history"]
        # App ping-pong: right after switching apps, act in the new app first (what the old one showed is in memory).
        if hist and hist[-1].get("operation") == "OPEN_APP" and hist[-1].get("from_app"):
            if hist[-1].get("app") == screen.get("app") and hist[-1]["from_app"] != screen.get("app"):
                avoid |= {f"open_app:{a.get('label')}" for a in screen.get("actions", []) if a.get("kind") == "open_app"}
            else:
                avoid.add(f"open_app:{hist[-1]['from_app']}")
        # Loops: a control already used twice on this very screen (toggled on/off, back and forth) is not offered a
        # third time. A wizard's "Continue" is a new screen each step; keys repeat on purpose (arrows, digits).
        fp = screen.get("fingerprint")
        here = [reach.key(str(h.get("kind")), str(h.get("action"))) for h in hist[-8:] if h.get("kind") in LOOP_KINDS and fp and h.get("from_fp") == fp]
        avoid |= {k for k in set(here) if here.count(k) >= 2}
        avoid |= reach.backward(hist, fp)  # it led back to a screen already seen (closed the menu it had opened)
        seen = self._seen_elsewhere(screen)
        notes = list(getattr(self, "feedback", []) or [])
        if getattr(self, "app_scope", ""):
            notes = [task_scope.stay_note(self.app_scope), *notes]  # every decision of a scoped task is told
        rejected = sorted({str(r) for r in self.state.get("rejected") or () if r})  # "no, not that one"
        if not avoid and not seen and not notes and not rejected:
            return screen
        return {**screen, **({"avoid": sorted(avoid)} if avoid else {}), **({"memory": seen} if seen else {}),
                **({"feedback": notes} if notes else {}), **({"rejected": rejected} if rejected else {})}

    def _seen_elsewhere(self, screen: dict[str, Any]) -> dict[str, str]:
        seen = getattr(self, "seen", {}) or {}
        return {app: text for app, text in seen.items() if app != screen.get("app")}

    def _remember(self, screen: dict[str, Any]) -> None:
        """Working memory across apps: the last text each app showed (what was read in Contacts, Mail …)."""
        if not isinstance(screen, dict) or not screen.get("app"):
            return
        seen = getattr(self, "seen", None)
        if seen is None:
            seen = self.seen = {}
        seen[str(screen["app"])] = (f"[{screen.get('title') or ''}] " + str(screen.get("text") or ""))[:1500]

    def _screen_news(self, screen: dict[str, Any]) -> Any:
        """What the screen watcher saw change (MAJOR) after `screen` was read, or None (no watcher: None)."""
        seen = getattr(self.desktop, "changed_since", None)
        if seen is None:
            return None
        from spacedive.see.watch import Event

        try:
            news = seen(screen)
        except Exception:  # noqa: BLE001  (the watch only helps; it never stops a step)
            return None
        return news if isinstance(news, Event) else None

    def _observe(self) -> dict[str, Any]:
        """AX snapshot plus, when useful, on-device vision elements (spacedive/brain/multimodal.py)."""
        from spacedive.brain import multimodal

        if self.screenshots:
            self._hold_pictures()
        early = None
        if not self.screenshots and getattr(self, "state", None) is None:  # the task's first read
            from spacedive import prep

            early = prep.early_screen(self.desktop)  # read while the talk key was held; fresh() checks it first
        screen = early if early is not None else self.desktop.observe(screenshot=self.screenshots)
        goal = getattr(self, "goal_text", None) or getattr(self, "state", {}).get("goal", "")
        if isinstance(screen, dict) and "actions" in screen:
            screen = shape_actions(screen, goal)
            if getattr(self, "app_scope", ""):  # a task kept in one app is never offered another app
                screen = {**screen, "actions": task_scope.offered(screen["actions"], self.app_scope)}
            only = [a.strip().lower() for a in os.environ.get("SPACEDIVE_ONLY_APPS", "").split(",") if a.strip()]
            if only and str(screen.get("app") or "").lower() not in only:
                print(f"  ■ {screen.get('app')} is not one of SPACEDIVE_ONLY_APPS: stopped", flush=True)
                self.cancel.set()
        screen = multimodal.enrich(screen, goal) if isinstance(screen, dict) and "actions" in screen else screen
        if isinstance(screen, dict) and "actions" in screen:
            # What the last click opened (plain-text menus, dropdown options) and named items out of view: clickable.
            screen = reach.extend(screen, getattr(self, "before_action", None), goal or "", getattr(self, "reach_carry", set()))
            self.reach_carry = {a["label"] for a in screen["actions"] if a.get("appeared") and a.get("role") == "option"}
        screen = _with_named_keys(screen, goal)
        if isinstance(screen, dict) and screen.get("not_responding"):
            note = "The app is not responding (its screen could not be read in time); wait or press Escape before acting."
            if note not in getattr(self, "feedback", []):
                self.feedback = [*getattr(self, "feedback", []), note][-FEEDBACK_KEEP:]
        self._remember(screen)
        return screen

    def _snap(self, x: float, y: float, screen: dict[str, Any], box: dict[str, float] | None = None) -> dict[str, Any] | None:
        from spacedive.see.desktop import snap_to_ax

        try:
            return snap_to_ax(x, y, screen.get("actions") or [], box=box)
        except Exception:  # noqa: BLE001  (snapping is an improvement, never a failure)
            return None

    def _act_snapped(self, action: dict[str, Any], decision: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
        """A vision point that fell on an AX control: act on the control through the normal AX path."""
        action = {**action, "kind": "click", "snapped": True}
        if not self._approved(action, action["id"], screen, None):
            return self.snapshot()
        from spacedive.pointer import buddy
        from spacedive.see import screen as scr

        buddy.get().fly_before_act(action, lang.t("Klick", "Click"))
        self.desktop.act(action, screen)  # re-reads the element (screen id, role, label, frame) right before the click
        scr.CACHE.invalidate()
        self._executed(action, action["id"], {**decision, "probabilities": {action["id"]: decision.get("confidence", 0.0)}},
                       screen, None, None, operation="CLICK")
        self._update_status()
        return self.snapshot()

    def _vision_click(self, action: dict[str, Any], selected: str, decision: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
        """A target the AX tree lacks, read on-device (text, clip, grid cell): click its box centre."""
        if not self.desktop.fresh(screen):
            raise StaleScreen("Screen changed since this decision. Choose again.")
        if not self._edit_again(action):
            snapped = self._snap(action["at"]["x"], action["at"]["y"], screen, action.get("rect"))
            if snapped is not None:
                return self._act_snapped(snapped, decision, screen)
        if not self._approved(action, selected, screen, None):
            return self.snapshot()
        from spacedive.pointer import buddy
        from spacedive.see import screen as scr

        buddy.get().fly_before_act(action, lang.t("Klick", "Click"))
        if self._edit_again(action):
            action = {**action, "kind": "double_click", "label": f"Double-click {action['label']}"}
            self.desktop.click_at(action["at"]["x"], action["at"]["y"], screen, count=2)
        else:
            self.desktop.click_at(action["at"]["x"], action["at"]["y"], screen)
        scr.CACHE.invalidate()
        self._executed(action, selected, decision, screen, None, None)
        self._update_status()
        return self.snapshot()

    def _update_status(self) -> None:
        state = self.state
        if state["status"] == "blocked":
            return
        repeated = state["history"][-3:]
        same = (len(repeated) == 3 and repeated[0]["kind"] in ("click", "fill", "open_app", "hover")
                and len({(h["action"], h["kind"], h.get("text"), h.get("operation")) for h in repeated}) == 1)
        stuck = len(repeated) == 3 and all(h["screen_changed"] is False and h["kind"] not in ("wait", "verify") for h in repeated)
        if not same and seesaw(state["history"]):
            # Two steps taking turns (open/close, here/there) and nothing changes: stop instead of looping.
            self.feedback = [*getattr(self, "feedback", []), "Alternating between two steps changed nothing."][-FEEDBACK_KEEP:]
            state["last_error"] = SEESAW_REASON
            state["status"] = "blocked"
            return
        if stuck and not same and self._vision_fallback_ok(state["screen"]):
            self.force_look = True  # before giving up: one look at the screen (the target may be missing from the AX tree)
            stuck = False
        # The very same step three times blocks even when the screen changes (real run: a loop clicking one button).
        state["status"] = "blocked" if stuck or same else "ready"

    def _stopped(self) -> bool:
        from spacedive import control

        return self.cancel.is_set() or control.cancelled()

    def _run_batch(self, decision: dict[str, Any], before: dict[str, Any], first: dict[str, Any], first_text: str | None) -> int:
        """Run the follow-ups Spacedive planned with the decision (one more field, then a key), re-checking before each.

        Stops at the first mismatch: another app or window, the typed value did not land, the follow-up target is
        gone, the user stopped the task or moved the mouse (takeover sets cancel). Returns how many ran."""
        state = self.state
        ran = 0
        prev_action, prev_text = first, first_text
        for step in decision.get("batch") or []:
            cur = state["screen"]
            if self._stopped():
                state["batch_stop"] = "cancelled"
                break
            if cur.get("pid") != before.get("pid") or cur.get("title") != before.get("title"):
                state["batch_stop"] = "window changed"
                break
            if cur.get("dialog") and cur.get("dialog") != before.get("dialog"):
                state["batch_stop"] = "a dialog appeared"  # not planned for: decide again on the new screen
                break
            if prev_action["kind"] == "fill" and not _value_landed(cur, prev_action, prev_text):
                state["batch_stop"] = "typed value not visible"
                break
            if step["kind"] == "fill":
                nxt = next((a for a in cur["actions"] if a["kind"] == "fill" and a.get("node") == step.get("node")), None)
            else:
                nxt = next((a for a in cur["actions"] if a["id"] == step["id"]), None)
            if nxt is None:
                state["batch_stop"] = "follow-up target gone"
                break
            text = step.get("text") if nxt["kind"] == "fill" else None
            if not self._approved(nxt, nxt["id"], cur, text):
                break
            try:
                self.desktop.act(nxt, cur, text=text)
            except StaleScreen:
                state["batch_stop"] = "stale"
                break
            operation = "TYPE_TEXT" if nxt["kind"] == "fill" else "PRESS_KEY"
            helper = {"model": "jev:select", "latency_ms": 0} if text is not None else None
            self._executed(nxt, nxt["id"], decision, cur, text, helper, operation=operation, batched=True)
            ran += 1
            prev_action, prev_text = nxt, text
        return ran

    # -------------------------------------------------------------- multi-step plans (spacedive/brain/planner.py)

    def _plan_long(self) -> bool:
        """A long task: a goal that reads as more than ~4 steps is planned before the first Spacedive call; a task still going
        after 4 steps is planned once at that point."""
        from spacedive.brain import planner

        hist = [h for h in self.state["history"] if h.get("kind") != "verify"]
        if hist and (len(hist) < planner.long_from() - 1 or getattr(self, "planned_long", False)):
            return False
        if not hist and not (planner.mode() == "always"
                             or planner.estimate_steps(self.state.get("base_goal") or self.state["goal"]) >= planner.long_from()):
            return False
        if not self._plan_allowed(self.state["screen"]):
            return False
        self.planned_long = True
        return True

    def _plan_unsure(self, decision: dict[str, Any] | None, screen: dict[str, Any]) -> bool:
        """Spacedive's next step is unsure (low probability), or a hesitant BLOCKED: worth one planner call (never for DONE,
        LOOK or a drag)."""
        from spacedive.brain import planner

        if not decision or decision.get("operation") not in ("CLICK", "TYPE_TEXT", "PRESS_KEY", "OPEN_APP", MENU, "BLOCKED"):
            return False
        if not self._plan_allowed(screen):
            return False
        p = min(float(decision.get("confidence") or 0.0), float((decision.get("probabilities") or {}).get(decision["choice"], 0.0)))
        return p < planner.unsure_below()

    def _plan_allowed(self, screen: dict[str, Any]) -> bool:
        from spacedive.brain import planner

        if planner.mode() == "off" or getattr(self, "plan_calls", 0) >= planner.max_calls():
            return False
        if screen.get("fingerprint") in getattr(self, "plan_seen", set()):
            return False  # this very screen was planned already
        return planner.available()

    def _make_plan(self, screen: dict[str, Any], reason: str) -> dict[str, Any] | None:
        """One planner call for this screen; returns the plan's first step as a decision, or None."""
        from spacedive.brain import planner

        self.plan_calls = getattr(self, "plan_calls", 0) + 1
        self.plan_seen = getattr(self, "plan_seen", set()) | {screen.get("fingerprint")}
        view = self._decision_view(screen)
        made = planner.plan(self.state["goal"], view, self.state["history"], avoid=set(view.get("avoid") or ()), reason=reason)
        self.state["text_calls"].append({"model": "plan:" + str(made.get("model") or planner.MODEL), "latency_ms": made["latency_ms"],
                                         "usage": made.get("usage", {}), "field": f"plan ({reason})",
                                         "value": [f"{s['op']} {s.get('index', '')}" for s in made["steps"]] or made.get("error")})
        steps = [s for s in made["steps"]]
        if not steps or steps[0]["op"] == "DONE":
            self.plan = None
            return None
        self.plan = {"steps": steps, "pid": screen.get("pid"), "title": screen.get("title"), "reason": reason}
        self._notify_plan()
        print(f"  ⇶ plan ({reason}, {made['latency_ms']} ms): " + " · ".join(f"{s['op']} {s.get('index', '')}" for s in steps), flush=True)
        return self._plan_next(screen)

    def _drop_plan(self, why: str) -> None:
        if getattr(self, "plan", None):
            left = len(self.plan["steps"])
            self.state.setdefault("plan_stops", []).append(why)
            print(f"  ⇶ plan dropped ({why}); {left} step(s) left to the Spacedive loop", flush=True)
            self.plan = None
            self._notify_plan()
        self.plan = None

    def _notify_plan(self) -> None:
        """Tell the panel which planned steps are still ahead (none when there is no plan). Feedback only."""
        on_plan = getattr(self, "on_plan", None)
        if on_plan is None:
            return
        plan = getattr(self, "plan", None)
        try:
            on_plan(list(plan["steps"]) if plan else [])
        except Exception:  # noqa: BLE001
            pass

    def _plan_next(self, screen: dict[str, Any]) -> dict[str, Any] | None:
        """The plan's next step on this fresh screen as a decision, or None (no plan, or a mismatch: plan dropped)."""
        plan = getattr(self, "plan", None)
        if not plan or not plan["steps"]:
            self.plan = None
            return None
        if self._stopped():
            self._drop_plan("cancelled")
            return None
        if screen.get("pid") != plan["pid"] or screen.get("title") != plan["title"]:
            self._drop_plan("another window")
            return None
        step = plan["steps"][0]
        if step["op"] == "DONE":
            self._drop_plan("the planner thinks it is done")
            return None
        want = step["action"]
        if want["kind"] in ("click", "fill"):
            cur = next((a for a in screen["actions"] if a["kind"] == want["kind"] and a.get("node") == want.get("node")
                        and a.get("label") == want.get("label")), None)
        else:
            cur = next((a for a in screen["actions"] if a["id"] == want["id"] and a["kind"] == want["kind"]), None)
        if cur is None:
            self._drop_plan("element gone")
            return None
        if f"{cur['kind']}:{cur.get('label')}" in set(getattr(self, "no_effect", set())):
            self._drop_plan("that step did nothing before")
            return None
        turned_down = {str(r) for r in self.state.get("rejected") or () if r}
        if turned_down:
            from spacedive.brain.policy import _rejected

            if _rejected(cur, turned_down):
                self._drop_plan("the user turned that one down")
                return None
        text = step.get("text")
        if step["op"] == "TYPE_TEXT":
            norm = lambda s: " ".join(str(s or "").lower().split())  # noqa: E731
            from_goal = norm(text) in norm(self.state.get("base_goal") or self.state["goal"])
            if cur.get("subrole") == "SecureTextField" and not from_goal:
                self._drop_plan("a password only comes from what the user said")
                return None
            if not from_goal and not can_write():
                self._drop_plan("text not in the goal")
                return None
            if norm(cur.get("value")) == norm(text):
                plan["steps"].pop(0)  # already there: nothing to type
                return self._plan_next(screen)
        plan["steps"].pop(0)
        self._notify_plan()
        op = step["op"]
        return {"choice": cur["id"], "operation": op, "target": step.get("index"), "confidence": 1.0,
                "probabilities": {cur["id"]: 1.0}, "operation_probabilities": {op: 1.0}, "target_probabilities": {},
                "latency_ms": 0, "usage": {}, "selected_text": text if op == "TYPE_TEXT" else None, "batch": [], "drag": None,
                "click_kind": "single", "text_asked": False, "menu": None, "model": "plan", "planned": True}

    # -------------------------------------------------------------- menu commands, done check

    def _menu(self, decision: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
        """A menu bar command (spacedive/see/menus.py): pressed through AX on the item; delete/quit commands ask first."""
        from spacedive.see import menus

        item = decision.get("menu") or {}
        action = {"id": "menu", "kind": "menu", "menu_id": item.get("id"), "label": menus.label(item) if item else "menu",
                  "shortcut": item.get("shortcut") or "", "title": item.get("title") or ""}  # keyboard fallbacks
        risky = menus.risky_shortcut(str(item.get("shortcut") or ""), str(item.get("path") or ""))
        from spacedive.pointer import buddy

        if item.get("rect"):
            _fly_ahead(buddy.get(), {**action, "rect": item["rect"]}, lang.t("Menü", "Menu"))  # while the check decides
        if not self._approved({**action, "label": action["label"] + risky}, "menu", screen, None):
            _call_off(buddy.get())
            return self.snapshot()
        if item.get("rect"):
            buddy.get().fly_before_act({**action, "rect": item["rect"]}, lang.t("Menü", "Menu"))
        self.desktop.act(action, screen)
        self._executed(action, "menu", decision, screen, None, None, operation=MENU)
        self._update_status()
        return self.snapshot()

    def _verified(self, screen: dict[str, Any]) -> bool:
        """DONE only with a yes from the done check. Not yet: go on with the verdict as feedback while steps are left,
        else "unverified". No verdict: "unverified" (the action may have worked; never repeat it)."""
        from spacedive.brain import verify

        if not verify.enabled() or not getattr(self, "verify_check", True):
            return True
        state = self.state
        why = verify.evident(screen, state["goal"], state["history"])
        if why:
            state["text_calls"].append({"model": "code:verify", "latency_ms": 0, "usage": {}, "field": "done check", "value": why})
            return True
        off = verify.app_check(screen, state["history"])
        if off:
            p, latency, note = 0.0, 0, f"Not finished yet: {off}. Look at the screen and carry on, or explain what is in the way."
        else:
            found = verify.done_probability(screen, state["goal"], state["history"])
            state["text_calls"].append({"model": "jev:verify", "latency_ms": found["latency_ms"], "usage": found.get("usage", {}),
                                        "field": "done check", "value": found.get("p")})
            p, latency = found.get("p"), found["latency_ms"]
            if p is None:
                return self._unverified()
            if p >= verify.THRESHOLD:
                return True
            note = f"The finish check says this is not done yet (p={p:.2f}). Look at the screen and carry on."
        if len(state["history"]) + 1 >= self._budget():
            return self._unverified()
        self.feedback = [*getattr(self, "feedback", []), note][-FEEDBACK_KEEP:]
        self.last_decision = None
        state["history"].append({
            "step": len(state["history"]) + 1, "action": note, "kind": "verify", "choice": "VERIFY", "probability": None,
            "confidence": p, "latency_ms": latency, "text": None, "text_helper": None, "text_latency_ms": 0, "operation": "VERIFY",
            "target": None, "batched": False, "screen_changed": False, "app": screen.get("app"), "usage": {},
            "executed_ms": self._elapsed(), "elapsed_ms": self._elapsed()})
        state["status"] = "ready"
        return False

    def _unverified(self) -> bool:
        self.state["status"] = "unverified"
        self.state["elapsed_ms"] = self._elapsed()
        self._notify(None, "UNVERIFIED")
        return False

    def _early_start(self, screen: dict[str, Any]) -> Any:
        """After a step that changed something: ask "is the whole task done?" while the next decision is made."""
        from spacedive.brain import verify

        hist = self.state["history"]
        if not verify.early_enabled() or not hist or getattr(self, "early_checked", -1) == len(hist):
            return None
        last = hist[-1]
        if last.get("kind") not in EARLY_KINDS or not last.get("screen_changed"):
            return None
        self.early_checked = len(hist)
        if verify.app_check(screen, hist):
            return 0.0
        from concurrent.futures import ThreadPoolExecutor

        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(verify.done_probability, screen, self.state["goal"], list(hist))
        pool.shutdown(wait=False)
        return future

    def _early_done(self, pending: Any) -> float | None:
        """The early answer: its probability when at or above the early threshold, else None."""
        from spacedive.brain import verify

        if pending is None or isinstance(pending, float):
            return None
        found = pending.result()
        self.state["text_calls"].append({"model": "jev:verify", "latency_ms": found["latency_ms"], "usage": found.get("usage", {}),
                                         "field": "early done check", "value": found.get("p")})
        p = found.get("p")
        return p if p is not None and p >= verify.EARLY_THRESHOLD else None

    # -------------------------------------------------------------- named shortcuts, cell edits, refused input

    def _direct_keys(self, screen: dict[str, Any]) -> dict[str, Any] | None:
        """Once per goal: "open the palette with command K and …" presses ⌘K first, in the app in front, no model call.
        A shortcut named for a later step ("… and then press cmd+s") stays an offered key for the model."""
        from spacedive.act import named_keys
        from spacedive.brain.brain import split_compound

        if getattr(self, "keys_tried", True):
            return None
        self.keys_tried = True
        goal = self.state.get("base_goal") or self.state["goal"]
        combo = named_keys.find(goal)
        if combo is None or self.state["history"] or named_keys.find(split_compound(goal)[0]) is None:
            return None
        key = next((a for a in screen.get("actions") or [] if a["id"] == f"key:{combo.spec}"), None)
        if key is None:
            return None
        return {"choice": key["id"], "operation": "PRESS_KEY", "target": combo.spec, "confidence": 1.0,
                "probabilities": {key["id"]: 1.0}, "operation_probabilities": {"PRESS_KEY": 1.0}, "latency_ms": 0,
                "usage": {}, "selected_text": None, "batch": [], "drag": None, "model": "code:keys"}

    def _edit_again(self, action: dict[str, Any]) -> bool:
        """The goal changes a value ("change the pears quantity to 12") and this cell / text was already single-clicked
        in this run without opening for editing: click it twice this time."""
        from spacedive.act.typing import REPLACE_WORDS

        if action.get("kind") != "click" or not REPLACE_WORDS.search(self.state.get("goal") or ""):
            return False
        if str(action.get("role") or "").lower() in EDIT_SKIP_ROLES:
            return False
        return any(h.get("kind") == "click" and h.get("action") == action.get("label") for h in self.state["history"][-4:])

    # -------------------------------------------------------------- time limit and one app (spacedive/act/task_scope.py)

    def _check_time(self) -> None:
        """Past --max-seconds: the task stops before its next step (a step already running is not cut off)."""
        deadline = getattr(self, "deadline", None)
        if deadline is None or time.monotonic() < deadline:
            return
        line = task_scope.time_line(getattr(self, "max_seconds", 0) or 0)
        self.state["status"] = "blocked"
        self.state["last_error"] = line
        self.state["elapsed_ms"] = self._elapsed()
        raise ValueError(line)

    def _scope_stop(self, line: str) -> None:
        self.state["status"] = "blocked"
        self.state["last_error"] = line
        self.state["elapsed_ms"] = self._elapsed()
        raise ValueError(line)

    def _keep_in_app(self) -> None:
        """--app: the task's app must be in front before a step is chosen. Another app in front (the task's first
        look, a link that opened a browser, a notification) is answered by bringing the task's app back, at most
        SCOPE_RETURNS times after the first step; the model is told what happened."""
        app = getattr(self, "app_scope", "")
        if not app:
            return
        state = self.state
        away = str(state["screen"].get("app") or "")
        if task_scope.same(away, app):
            return
        started = bool(state["history"])
        if getattr(self.desktop, "dry", False):
            self._scope_stop(f"Stopped: {app} is not in front, and a dry run does not switch apps.")
        if started:
            self.scope_returns = getattr(self, "scope_returns", 0) + 1
            if self.scope_returns > task_scope.SCOPE_RETURNS:
                self._scope_stop(f"Stopped: {away or 'another app'} keeps coming to the front, and this task stays in {app}.")
        if not BRING_BACK(app):
            self._scope_stop(f"Stopped: {app} did not come to the front.")
        state["screen"] = self._observe()
        if not task_scope.same(str(state["screen"].get("app") or ""), app):
            self._scope_stop(f"Stopped: {app} did not come to the front.")
        self.last_decision = None
        if started and away:
            note = f"{away} came to the front after the last step; this task stays in {app}, so {app} was brought back."
            self.feedback = [*getattr(self, "feedback", []), note][-FEEDBACK_KEEP:]

    def _scope_why(self, selected: str, decision: dict[str, Any], screen: dict[str, Any]) -> str:
        """Why this step may not run in a task kept in one app ("" = it may)."""
        app = getattr(self, "app_scope", "")
        if not app:
            return ""
        row = next((a for a in screen.get("actions") or [] if a.get("id") == selected), None)
        if row is None and str(selected).startswith("app:"):  # offered to nobody, but a plan or a guess named it
            row = {"kind": "open_app", "app": str(selected)[4:], "label": str(selected)[4:]}
        return task_scope.refusal(row or {"kind": str(decision.get("operation") or "")}, screen, app)

    def _scope_refused(self, selected: str, screen: dict[str, Any], why: str) -> dict[str, Any]:
        """A step that would leave the task's app: not run. The model reads why and chooses a step inside the app;
        after SCOPE_REFUSALS such steps in a row the task stops."""
        state = self.state
        print(f"  · refused: {why}", flush=True)
        self.last_decision = None
        self._drop_plan("a step would leave the app")
        self.scope_refusals = getattr(self, "scope_refusals", 0) + 1
        self.no_effect = getattr(self, "no_effect", set()) | {f"open_app:{str(selected)[4:]}"} if str(selected).startswith("app:") \
            else getattr(self, "no_effect", set())
        self.feedback = [*getattr(self, "feedback", []), f"Refused: {why}"][-FEEDBACK_KEEP:]
        if self.scope_refusals >= task_scope.SCOPE_REFUSALS:
            state["status"] = "blocked"
            state["last_error"] = f"Stopped: this needs another app, and the task stays in {self.app_scope}."
            state["elapsed_ms"] = self._elapsed()
            self._notify(None, "BLOCKED")
            return self.snapshot()
        state["status"] = "ready"
        return self.snapshot()

    def _input_refused(self, action: dict[str, Any], screen: dict[str, Any], why: str) -> dict[str, Any]:
        """Typing did not land (a date picker, a read-only field) or no value could be written: note it, do not offer
        typing into that field again on this screen, and choose again (clicking the field opens its picker)."""
        state = self.state
        print(f"  · typing into {action.get('label')!r} refused: {why}", flush=True)
        self.pending_text = None
        self.last_decision = None
        self.no_effect = getattr(self, "no_effect", set()) | {f"fill:{action.get('label')}"}
        state["history"].append({
            "step": len(state["history"]) + 1, "action": f"Typing into {action.get('label')} did not work (a picker or "
            "read-only field: click it, then choose)", "kind": "fill", "choice": action.get("id"), "probability": None,
            "confidence": None, "latency_ms": 0, "text": None, "text_helper": None, "text_latency_ms": 0,
            "operation": "TYPE_TEXT", "target": None, "batched": False, "screen_changed": False, "app": screen.get("app"),
            "from_app": screen.get("app"), "from_fp": screen.get("fingerprint"), "usage": {}, "executed_ms": self._elapsed(),
            "elapsed_ms": self._elapsed()})
        from spacedive.see import screen as scr

        scr.CACHE.invalidate()
        state["screen"] = self._observe()  # a click into the field may have opened its calendar already
        if state["screen"]["fingerprint"] != screen["fingerprint"]:
            state["history"][-1]["screen_changed"] = True
        state["status"] = "ready"
        self._update_status()
        return self.snapshot()

    # -------------------------------------------------------------- drag and drop

    def _direct_drag(self, screen: dict[str, Any]) -> dict[str, Any] | None:
        """Once per goal: parse "drag X to Y" / "move X to tomorrow" and find both ends on this screen by code."""
        from spacedive.act import drag

        if getattr(self, "drag_tried", True):
            return None
        self.drag_tried = True
        goal = self.state.get("base_goal") or self.state["goal"]
        notes = self.state.get("amendments") or []
        req = drag.parse(notes[-1]) if notes else None
        req = req or drag.parse(goal)
        if req is None:
            return None
        found = drag.plan(screen, req)
        spec: dict[str, Any] | None = None
        if found["need"] is None and found["mode"] != "noop":
            spec = {"source": found["source"], "target": found["target"], "mode": found["mode"]}
        elif found["need"] == "date column" and found["source"] is not None and found["date"] is not None:
            spec = self._vision_column(found["source"], found["date"], screen)
        if spec is None:
            print(f"  ⇢ drag: {req.source!r} → {req.target or req.position!r}: {found['need'] or 'nothing to do'} on this screen; asking the model", flush=True)
            return None
        return {"choice": DRAG, "operation": DRAG, "target": None, "confidence": 1.0, "probabilities": {DRAG: 1.0},
                "operation_probabilities": {DRAG: 1.0}, "latency_ms": 0, "usage": {}, "selected_text": None, "batch": [],
                "drag": spec, "model": "code:drag"}

    def _vision_column(self, source: dict[str, Any], day: Any, screen: dict[str, Any]) -> dict[str, Any] | None:
        """The day column is not in the AX tree: one screenshot → box of that day's column → drop at its x, the event's y."""
        from spacedive.act import drag
        from spacedive.brain import vision

        locate = getattr(self, "locate", None)
        if not self._vision_fallback_ok(screen) or locate is None:
            return None
        self.vision_tries = getattr(self, "vision_tries", 0) + 1
        from spacedive.brain import multimodal

        window = multimodal.fallback_shot(screen)  # this step's front-window frame, from memory, when vision read it
        if window is not None:
            shot, view = window
        else:
            view = screen.get("view") or self.desktop.view()
            self._hold_pictures()
            shot = self.desktop.screenshot(view, max_side=vision.MAX_SIDE)
        label = day.strftime("%A %d %B %Y")
        found = locate(f"The header or column of the day {label} in the calendar grid (where an event moved to that day goes)",
                       shot, self.state["history"])
        self.state["text_calls"].append({"model": "jev:vision", "latency_ms": found.get("latency_ms", 0), "usage": found.get("usage", {}),
                                         "field": "drag column", "value": found.get("centre")})
        if not found.get("found"):
            return None
        x, _ = vision.to_screen(found["centre"], view)
        _, y = drag.centre(source["rect"])
        return {"source": source, "target": None, "to": {"x": x, "y": y}, "mode": "column", "target_label": label}

    def _drag(self, decision: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
        spec = decision.get("drag") or {}
        src, dst = spec.get("source"), spec.get("target")
        if not src or (dst is None and not spec.get("to")):
            raise ValueError("A drag needs a source and a target")
        dst_label = str((dst or {}).get("label") or spec.get("target_label") or "")
        from spacedive.act import drag

        # An end read on-device (vision element, node "v3") has no AX element: it is dragged by its box on screen.
        src_ax = type(src.get("node")) is int
        dst_ax = dst is not None and type(dst.get("node")) is int
        mode = spec.get("mode") or "centre"
        action = {"id": "drag", "kind": "drag", "label": drag.describe(str(src.get("label") or ""), dst_label),
                  "node": src["node"] if src_ax else None, "rect": src.get("rect"), "mode": mode,
                  "to_node": dst["node"] if dst_ax else None, "to": spec.get("to")}
        if not src_ax:
            if not src.get("rect"):
                raise ValueError("A drag needs a source with a box")
            x, y = drag.centre(src["rect"])
            action["from"] = {"x": x, "y": y}
        if dst is not None and not dst_ax:
            if not dst.get("rect") or not src.get("rect"):
                raise ValueError("A drag needs a target with a box")
            x, y = drag.drop_point(src["rect"], dst["rect"], mode)
            action["to"] = {"x": x, "y": y}
        if not (self.desktop.fresh(screen, {"kind": "click", "node": src["node"]}) if src_ax else self.desktop.fresh(screen)):
            raise StaleScreen("Screen changed before the drag. Choose again.")
        risky = " (delete)" if re.search(r"\b(?:trash|bin|papierkorb)\b", dst_label, re.I) else ""
        if not self._approved({**action, "label": action["label"] + risky}, "drag", screen, None):
            return self.snapshot()
        from spacedive.pointer import buddy

        buddy.get().fly_before_act(action, lang.t("Ziehen", "Drag"))
        self.desktop.drag(action, screen)
        self._executed(action, "drag", decision, screen, None, None, operation=DRAG)
        self._update_status()
        if self.state["status"] == "ready" and self._drag_done(self.state["screen"]):
            # The screen shows it done (the event is in that day's column, the clip leads the row): stop here,
            # no model call that might drag it again.
            self.state["status"] = "done"
            self.state["elapsed_ms"] = self._elapsed()
            self._notify(None, "DONE")
        return self.snapshot()

    def _pointer(self, decision: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
        """Double-click, right-click, hover or click a plain element at its live centre (real pointer events)."""
        from spacedive.act import pointer

        spec = decision["pointer"]
        op, target = spec["op"], innermost(spec["target"], screen)
        verbs = {pointer.DOUBLE: ("Doppelklick", "Double-click"), pointer.RIGHT: ("Rechtsklick", "Right-click"),
                 pointer.ADD: ("Befehl-Klick", "Command-click"),
                 pointer.HOVER: ("Zeigen", "Hover"), pointer.CLICK_AT: ("Klick", "Click")}
        verb = lang.t(*verbs[op])
        action = {"id": op.lower(), "kind": "click" if op != pointer.HOVER else "hover",
                  "label": f"{verb} {str(target.get('label') or '')[:60]}".strip(),
                  "node": target.get("node") if type(target.get("node")) is int else None,
                  "rect": target.get("rect") or (target.get("at") and {"x": target["at"]["x"], "y": target["at"]["y"], "w": 0, "h": 0})}
        node = target.get("node")
        check = {"kind": "click", "node": node} if type(node) is int else None  # vision boxes have no AX node
        if not self.desktop.fresh(screen, check):
            raise StaleScreen("Screen changed before the gesture. Choose again.")
        if op != pointer.HOVER and not self._approved(action, op, screen, None):
            return self.snapshot()
        from spacedive.pointer import buddy

        buddy.get().fly_before_act(action, verb)
        self.desktop.pointer(op, action, screen)
        self._executed(action, op, decision, screen, None, None, operation=op)
        self._update_status()
        return self.snapshot()

    def _direct_click(self, screen: dict[str, Any]) -> dict[str, Any] | None:
        """Once per goal, as the first step: "click Downloads" / "tap the Share button" when exactly one control on
        the screen carries that name → that control, no model call. Anything else (two controls of that name, a
        partial name, a longer request) goes to the model. The click still passes the safety check."""
        if getattr(self, "click_tried", True) or self.state["history"]:
            return None
        self.click_tried = True
        row = exact_label(self.state.get("base_goal") or self.state["goal"], screen.get("actions") or [])
        if row is None:
            return None
        return {"choice": row["id"], "operation": "CLICK", "target": row["id"], "confidence": 1.0,
                "probabilities": {row["id"]: 1.0}, "operation_probabilities": {"CLICK": 1.0}, "latency_ms": 0,
                "usage": {}, "selected_text": None, "batch": [], "drag": None, "model": "code:label"}

    def _direct_select(self, screen: dict[str, Any]) -> dict[str, Any] | None:
        """Once per goal: "select the word elephant", when that text is on the screen → a selection by the pointer, no model."""
        from spacedive.act import pointer

        if getattr(self, "select_tried", True):
            return None
        self.select_tried = True
        want = pointer.select_target(self.state.get("base_goal") or self.state["goal"])
        if not want or want.lower() not in str(screen.get("text") or "").lower():
            return None
        return {"choice": "select_text", "operation": pointer.SELECT, "target": None, "confidence": 1.0,
                "probabilities": {"select_text": 1.0}, "operation_probabilities": {pointer.SELECT: 1.0}, "latency_ms": 0,
                "usage": {}, "selected_text": None, "batch": [], "drag": None, "pointer": None, "select": want,
                "model": "code:select"}

    def _select(self, decision: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
        from spacedive.act import pointer

        want = decision["select"]
        done = self.desktop.select_text(want, screen)
        if not done:
            print(f"  ⇢ select: {want!r} has no text bounds here; asking the model", flush=True)
            self.state["status"] = "ready"
            return self.snapshot()
        action = {"id": "select_text", "kind": "select", "label": lang.t("Markiere „{t}“", "Select “{t}”", t=want[:50]),
                  "rect": done.get("rect")}
        self._executed(action, "select_text", decision, screen, None, None, operation=pointer.SELECT)
        self._update_status()
        return self.snapshot()

    def _drag_done(self, screen: dict[str, Any]) -> bool:
        from spacedive import amend
        from spacedive.act import drag

        if amend.waiting(self):
            return False
        notes = self.state.get("amendments") or []
        req = (drag.parse(notes[-1]) if notes else None) or drag.parse(self.state.get("base_goal") or self.state["goal"])
        try:
            return drag.satisfied(screen, req)
        except Exception:  # noqa: BLE001  (a check that cannot decide leaves it to the model)
            return False

    def _vision_fallback_ok(self, screen: dict[str, Any]) -> bool:

        tried = getattr(self, "vision_seen", set())
        from spacedive.brain import multimodal

        return (multimodal.fallback_mode() != "off" and screen["fingerprint"] not in tried
                and getattr(self, "vision_tries", 0) < VISION_MAX and getattr(self, "locate", None) is not None)

    def _look_and_click(self, decision: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
        """One screenshot → Spacedive 1.14 box → click its centre, if the screen is still the one decided on."""
        from spacedive.brain import vision

        state = self.state
        self.vision_tries = getattr(self, "vision_tries", 0) + 1
        self.vision_seen = getattr(self, "vision_seen", set()) | {screen["fingerprint"]}
        locate = getattr(self, "locate", None)
        from spacedive.brain import multimodal as _mm

        if _mm.fallback_mode() == "off" or locate is None:
            state["status"] = "blocked"
            state["last_error"] = "Vision is off"
            self._notify(None, "BLOCKED")
            return self.snapshot()
        from spacedive.brain import multimodal

        window = multimodal.fallback_shot(screen)  # the front window only, ≤1280 px JPEG, from memory
        if window is not None:
            shot, view = window
        else:
            view = screen.get("view") or self.desktop.view()
            self._hold_pictures()
            shot = self.desktop.screenshot(view, max_side=vision.MAX_SIDE)
        if multimodal.fallback_mode() == "chat":
            locate = multimodal.chat_locate
        found = locate(state["goal"], shot, state["history"])
        state["text_calls"].append({"model": "jev:vision", "latency_ms": found.get("latency_ms", 0), "usage": found.get("usage", {}),
                                    "field": "screenshot", "value": found.get("centre")})
        if not found.get("found") and locate is not multimodal.chat_locate and _second_look_ok():
            # Spacedive's box found nothing: one image chat model (gpt-6-luna, ~1 s; engine benchmark 15/15) looks once more.
            second = multimodal.chat_locate(state["goal"], shot, state["history"])
            state["text_calls"].append({"model": "chat:vision", "latency_ms": second.get("latency_ms", 0),
                                        "usage": second.get("usage", {}), "field": "screenshot", "value": second.get("centre")})
            if second.get("found"):
                found = second
        state["elapsed_ms"] = self._elapsed()
        if not found.get("found") and not decision.get("after_blocked"):
            # Spacedive chose to look, but nothing was found: choose again on this screen, without LOOK (the AX controls remain).
            state["last_error"] = f"Not found on the screen: {found.get('reason', '')}".strip()
            state["status"] = "ready"
            self.last_decision = None
            return self.snapshot()
        if not found.get("found"):
            state["status"] = "blocked"
            state["last_error"] = self._missing_line(screen)
            self._notify(None, "BLOCKED")
            return self.snapshot()
        x, y = vision.to_screen(found["centre"], view)
        b = found["box"]
        rect = {"x": view["x"] + b["left"] * view["w"], "y": view["y"] + b["top"] * view["h"],
                "w": (b["right"] - b["left"]) * view["w"], "h": (b["bottom"] - b["top"]) * view["h"]}
        if min(rect["w"], rect["h"]) < multimodal.ZOOM_BELOW_PT and locate is not multimodal.chat_locate:
            zoomed = multimodal.zoom_shot(screen, x, y)
            if zoomed is not None:
                zshot, zview = zoomed
                # The chat vision model places the box centre more exactly on a zoomed crop (measured on a 16 px
                # toolbar icon: centre 185 vs the icon's 184; Spacedive's box edge 193-195); Spacedive when chat vision is off.
                zlocate = multimodal.chat_locate if _second_look_ok() else locate
                try:
                    second = zlocate(state["goal"], zshot, state["history"])
                except Exception as e:  # noqa: BLE001  (the first look still stands)
                    second = {"found": False, "reason": str(e)}
                state["text_calls"].append({"model": "vision-zoom", "latency_ms": second.get("latency_ms", 0),
                                            "usage": second.get("usage", {}), "field": "zoom", "value": second.get("centre")})
                if second.get("found"):
                    x, y = vision.to_screen(second["centre"], zview)
                    zb = second["box"]
                    rect = {"x": zview["x"] + zb["left"] * zview["w"], "y": zview["y"] + zb["top"] * zview["h"],
                            "w": (zb["right"] - zb["left"]) * zview["w"], "h": (zb["bottom"] - zb["top"]) * zview["h"]}
        from spacedive.act import pointer

        gesture = pointer.pending(state.get("base_goal") or state["goal"], state["history"])  # "double-click X": not a plain click
        snapped = None if gesture else self._snap(x, y, screen, rect)
        if snapped is not None:
            # The box lands on a control the AX tree has: click that control (re-read and hit-tested), not the pixel.
            decision = {**decision, "confidence": min(float(decision.get("confidence", 0)), float(found["confidence"]))}
            return self._act_snapped(snapped, decision, screen)
        # The label says what the click was for: the next decision sees it in recent_actions (a bare "screen point"
        # made it click the same goal again after it had already worked, real run on a 16 px icon).
        action = {"id": LOOK, "kind": "click", "label": lang.t("Per Bild geklickt für: {g}", "Clicked by looking, for: {g}",
                                                               g=str(state.get("base_goal") or state["goal"])[:70]),
                  "rect": rect, "at": {"x": x, "y": y}}
        if not self.desktop.fresh(screen):
            raise StaleScreen("Screen changed while looking. Choose again.")
        if not self._approved(action, LOOK, screen, None):
            return self.snapshot()
        from spacedive.pointer import buddy

        buddy.get().fly_before_act(action, lang.t("Klick", "Click"))
        if gesture:
            self.desktop.pointer_at(gesture, x, y, screen)
        else:
            self.desktop.click_at(x, y, screen)
        decision = {**decision, "confidence": min(float(decision.get("confidence", 0)), float(found["confidence"]))}
        self._executed(action, LOOK, decision, screen, None, None, operation=gesture or LOOK)
        self._update_status()
        return self.snapshot()

    def _missing_line(self, screen: dict[str, Any]) -> str:
        """What the person hears when the task cannot go on: what was looked at and what was not found."""
        goal = " ".join(str(self.state.get("base_goal") or self.state.get("goal") or "").split())
        goal = goal[:80] + ("…" if len(goal) > 80 else "")
        where = str(screen.get("title") or screen.get("app") or "").strip()[:60]
        return "Stopped: " + lang.t("Ich habe {w} gelesen und angeschaut, aber nichts gefunden, womit „{g}“ geht.",
                                    "I read and looked at {w}, but found nothing there that does “{g}”.",
                                    w=f"“{where}”" if where else lang.t("den Bildschirm", "the screen"), g=goal)

    def stale(self, error: StaleScreen) -> None:
        """A decision was rejected before input. Re-observe; give up on a choice that keeps failing."""
        state = self.state
        self._ran().release(getattr(self, "acting_aid", ""))  # refused before input: nothing went out, it may run again
        if getattr(self, "allowed_step", False):  # allowed, but the page moved first: the same step is not asked again
            self.allowed_step = False
            broker.get().give_back()
        self._drop_plan("the screen changed before a planned step")
        self.stale_streak += 1
        key = f"{state['screen']['fingerprint']}:{(self.last_decision or {}).get('decision', {}).get('choice')}"
        self.failures = (key, self.failures[1] + 1) if self.failures[0] == key else (key, 1)
        state["decision"] = None
        state["status"] = "ready"
        state["last_error"] = str(error)
        before = state["screen"]
        choice = (self.last_decision or {}).get("decision", {}).get("choice")
        label = next((a.get("label") for a in before.get("actions") or [] if a.get("id") == choice), choice) or "the last step"
        state["screen"] = self._observe()
        state["elapsed_ms"] = self._elapsed()
        # Failures and unexpected changes are told to the next decision (feedback), so it re-plans instead of repeating.
        self.feedback = [*getattr(self, "feedback", []), f"{label} failed: {error}"][-FEEDBACK_KEEP:]
        if state["screen"].get("fingerprint") != before.get("fingerprint"):
            self.feedback = [*self.feedback, REPLAN][-FEEDBACK_KEEP:]
        if self.failures[1] >= SAME_ACTION_FAILURES and state["screen"]["fingerprint"] == key.split(":")[0]:
            state["status"] = "blocked"
            state["last_error"] = f"Execution kept failing on an unchanged screen: {error}"
            raise ValueError(state["last_error"])

    def _notify(self, action: dict[str, Any] | None, operation: str, text: str | None = None) -> None:
        if self.on_step:
            self.on_step({"action": action, "operation": operation, "text": text, "step": len(self.state["history"])})

    def run(self) -> Iterator[dict[str, Any]]:
        while self.state["status"] not in {"done", "blocked", "unverified", "dry_run"}:
            yield self.command("tick")
            if getattr(self.desktop, "dry", False) and self.desktop.planned:
                # Dry run (spacedive/act/dry.py): one planned step on the real screen, nothing posted; the screen cannot
                # change, so a second step would be a guess.
                self.state["status"] = "dry_run"
                self.state["elapsed_ms"] = self._elapsed()
                yield self.snapshot()

    def close(self) -> None:
        from spacedive import amend

        amend.detach(self)
        self._close_left_menu()
        from spacedive.see import screen as scr

        scr.CACHE.clear()  # no pixels are kept after the task
        self.desktop.close()

    def _close_left_menu(self) -> None:
        """A task that ends (not done) right after a right-click or hover leaves its menu open; the next app click then
        lands in a dead menu and AppleEvents to the app time out (real run). One Escape closes it."""
        from spacedive.act import actions, pointer

        hist = self.state.get("history") or []
        if self.state.get("status") != "done" and hist and hist[-1].get("operation") in (pointer.RIGHT, pointer.HOVER, LOOK) \
                and not self._stopped():
            try:
                actions.press("escape")
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "Agent":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()


# ------------------------------------------------------------------ CLI


def innermost(target: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
    """A container picked for a pointer gesture → the smallest element inside it with the same label. Real run: Spacedive
    picked the page-wide group "Open me" (1420×336) instead of the 66×19 text "Open me"; its centre missed the box."""
    r, label = target.get("rect"), str(target.get("label") or "").strip()
    if not r or not label:
        return target
    best = target
    for a in [*(screen.get("drag_nodes") or []), *screen.get("actions", [])]:
        q = a.get("rect")
        if not q or str(a.get("label") or "").strip() != label or a.get("node") == target.get("node"):
            continue
        inside = q["x"] >= r["x"] - 1 and q["y"] >= r["y"] - 1 and q["x"] + q["w"] <= r["x"] + r["w"] + 1 \
            and q["y"] + q["h"] <= r["y"] + r["h"] + 1
        if inside and q["w"] * q["h"] < best["rect"]["w"] * best["rect"]["h"]:
            best = a
    return best


_APP_NOUNS = {"Mail": ("mail", "email", "e-mail", "inbox"), "Calendar": ("calendar", "kalender"),
              "Notes": ("note", "notes", "notiz", "notizen"), "Finder": ("finder", "folder", "ordner"),
              "System Settings": ("system settings", "systemeinstellungen"), "Reminders": ("reminder", "erinnerung")}


def named_apps(goal: str, apps: list[str]) -> set[str]:
    """Apps the goal names (by name, a German name, or a plain noun such as 'email' for Mail)."""
    from spacedive.routes.script import ALIASES

    low = f" {goal.lower()} "
    out = set()
    for app in apps:
        names = [app, *ALIASES.get(app, []), *_APP_NOUNS.get(app, ())]
        if any(re.search(rf"(?<![\w-]){re.escape(n.lower())}(?![\w])", low) for n in names):
            out.add(app)
    return out


WINDOW_BUTTONS = {"CloseButton", "MinimizeButton", "ZoomButton", "FullScreenButton"}
_WINDOW_WORDS = re.compile(r"\b(close|minimi[sz]e|zoom|full ?screen|maximi[sz]e|quit|schlie(ss|ß)\w*|minimier\w*|vollbild)\b", re.I)
_BROWSER_WORDS = re.compile(
    r"\b(tabs?|address|url|link bar|bookmarks?|reading list|reload|refresh|back|forward|sidebar|reader|extensions?|"
    r"page menu|share|download|history|window|zoom|translate|private|profile|tab group|lesezeichen|neu laden|zurück|"
    r"seitenleiste|fenster|website|web ?site|go to|open .*\.\w{2,}|search the web|google)\b", re.I)


_TAB_WORDS = re.compile(r"\b(?:tabs?|reiter|onglets?|schede|pestañas?)\b", re.I)
_TITLE_SITE = re.compile(r"\s(?:\||-|–|—|·|/)\s([^|·–—/-]{1,40})$")


def site_of(title: str) -> str:
    """The site a page title ends with: "(3) Feed | LinkedIn" → "linkedin", "lofi - YouTube" → "youtube"."""
    m = _TITLE_SITE.search((title or "").strip())
    return m.group(1).strip().casefold() if m else ""


def shape_actions(screen: dict[str, Any], goal: str) -> dict[str, Any]:
    """Per goal: key chords the goal names become PRESS_KEY targets; switching to another app is offered only for
    apps the goal names (real-screen run: "turn on email notifications" on a web page opened Mail three times,
    "select budget.xlsx" opened Finder). With no usable window in front, every app stays on offer."""
    from spacedive.act import pointer

    acts = list(screen["actions"])
    on_screen = any(a.get("kind") in ("click", "fill") for a in acts)
    page_shown = any(a.get("web") for a in [*acts, *(screen.get("drag_nodes") or [])])
    if page_shown and not _BROWSER_WORDS.search(goal or ""):
        # A request about the page: the browser's own toolbar is not offered. Real run: with the page target out of
        # reach, Spacedive pressed Safari's Page Menu → "Hide Distracting Items" / Highlights "Turn On", typed the goal into
        # the address bar, and opened the sidebar.
        acts = [a for a in acts if a.get("kind") not in ("click", "fill") or a.get("web")]
        if screen.get("drag_nodes"):
            screen["drag_nodes"] = [a for a in screen["drag_nodes"] if a.get("web")]
        if screen.get("menu"):
            screen["menu"] = []  # the browser's menu bar too (real run: "the File menu on the page" → Safari File › Export as PDF › Save)
    if page_shown and not _TAB_WORDS.search(goal or ""):
        # Other tabs of the site in front add nothing for a request about this page. Real run: "go to my connections"
        # on LinkedIn picked a tab titled "… | LinkedIn" instead of the page's own My Network link.
        here = site_of(str(screen.get("title") or ""))
        acts = [a for a in acts if not (a.get("subrole") == "TabButton" and (a.get("selected") or
                                                                           (here and site_of(str(a.get("label") or "")) == here)))]
    if not _WINDOW_WORDS.search(goal or ""):
        # The window's own close/minimize/zoom buttons only when the request is about the window (real run: a page task
        # with its target out of reach clicked Safari's close button and a window was gone).
        acts = [a for a in acts if str(a.get("subrole") or "") not in WINDOW_BUTTONS]
    if on_screen:
        named = named_apps(goal, [a["app"] for a in acts if a.get("kind") == "open_app"])
        acts = [a for a in acts if a.get("kind") != "open_app" or a["app"] in named]
        have = {a["id"] for a in acts}
        acts += [a for a in pointer.chords(goal).values() if a["id"] not in have]
    if len(acts) != len(screen["actions"]):
        screen["actions"] = acts  # in place: callers keep the observation object they were given
    return screen


def describe_step(action: dict[str, Any] | None, operation: str, text: str | None) -> str:
    if action is None:
        # Never the raw word: the panel and the log line say it plainly.
        return {"BLOCKED": lang.t("Kann nicht weiter", "Can't go on"), "DONE": lang.t("Fertig", "Done")}.get(operation, operation)
    label = action["label"]
    if operation == "TYPE_TEXT":
        return f"Type “{text}” into {label}"
    if operation == "OPEN_APP":
        return f"Open {label}"
    if operation == "PRESS_KEY":
        return f"Press {action['key'].replace('_', ' ')}"
    if operation == "DRAG":
        return f"Drag {label}"
    if operation == "CLICK":
        return f"Click {label}"
    return label


def run_browser(args: argparse.Namespace) -> None:
    from spacedive.modes.web import WebAgent

    def show(step: dict[str, Any]) -> None:
        print(f"  ▶ {describe_step(step['action'], step['operation'], step['text'])}")

    display = args.display or os.environ.get("AGENT_DISPLAY") or None
    with WebAgent(args.goal, url=args.url, display=display, record_dir=args.record, on_step=show) as agent:
        print(f"page: {agent.state['page']['url']}")
        for st in agent.run():
            d = st["decisions"][-1] if st["decisions"] else None
            if d:
                print(f"{st['elapsed_ms']:>6} ms  {d['operation']:<9} target={d['target']}  conf={d['confidence']:.2f}  jev {d['latency_ms']} ms")
        st = agent.state
        rec = None
        if args.recommend and st["status"] != "done":
            print("\n  ✗ no recommendation: the run did not finish (status " + st["status"] + ")")
        elif args.recommend:
            try:
                rec = agent.recommend()
            except ValueError as e:
                print(f"\n  ✗ no recommendation: {e}")
        if args.recommend and rec:
            print(f"\n  ★ {rec['spoken']}")
            print(f"    {rec['considered']} listings read in {rec['harvest_ms']} ms · pick confidence {rec['confidence']:.2f}")
            for r in rec["ranked"][:5]:
                print(f"      {r['p']:.0%}  {r['summary']}\n           {r['href'] or '(no direct link)'}")
            import json as _json
            from datetime import datetime

            runs = Path("runs")
            runs.mkdir(exist_ok=True)
            out = runs / f"{datetime.now():%Y%m%d-%H%M%S}.json"
            out.write_text(_json.dumps({"goal": args.goal, "status": st["status"], "recommendation": rec["summary"], "reason": rec["reason"],
                                        "listing_url": rec["listing"].get("href") or agent.state["page"]["url"],
                                        "candidates": [{"summary": r["summary"], "p": r["p"], "url": r["href"]} for r in rec["ranked"]],
                                        "elapsed_ms": st["elapsed_ms"]}, indent=2))
            print(f"    saved: {out}")
            print(f"    opened: {agent.state['page']['url'][:120]}")
            if args.message:
                print(f"\n  ✉ messaging up to {args.max_messages} seller(s): {args.message!r}")
                for r in agent.message_sellers(args.message, args.max_messages):
                    print(f"  ✉ {r['status'].upper()} after {r['actions']} actions · {r['listing'][:60]}")
        c = run_costs(st["decisions"], st["text_calls"])
        print(f"{st['elapsed_ms']:>6} ms  {len(st['history'])} actions  {st['status'].upper()}  ({c['jev']['requests']} Spacedive calls, "
              f"{c['jev']['input_tokens']:,} input tokens, {usd(c['total_usd'])})  {st['page']['url'][:100]}")


def main() -> None:
    p = argparse.ArgumentParser(prog="spacedive-agent", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--goal", action="append", required=True, help="Natural-language goal. Repeat for an ordered list.")
    p.add_argument("--choose", action="store_true", help="pause for Enter before each execution")
    p.add_argument("--record", help="directory for screenshots after every step")
    p.add_argument("--elements", action="store_true", help="print the element table before each decision")
    p.add_argument("--display", default=None, help="confine to one monitor: left, right, main, or an index (default AGENT_DISPLAY)")
    p.add_argument("--driver", choices=["browser", "desktop"], default=os.environ.get("TASK_DRIVER", "browser"),
                   help="browser: Chrome via CDP (default); desktop: Accessibility tree (experimental)")
    p.add_argument("--url", default=None, help="browser driver: page to start on (default TASK_START_URL or Google)")
    p.add_argument("--recommend", action="store_true", help="browser driver: after the run, harvest the listings, let Spacedive pick one, open it")
    p.add_argument("--message", default=None, help="browser driver: after opening the recommended listing, send the seller this exact message")
    p.add_argument("--max-messages", type=int, default=1, help="message up to this many of the recommended sellers, best first")
    args = p.parse_args()
    if args.message:
        args.recommend = True
    if args.driver == "browser":
        return run_browser(args)

    def show(step: dict[str, Any]) -> None:
        print(f"  ▶ {describe_step(step['action'], step['operation'], step['text'])}")

    with Agent(args.goal, record_dir=args.record, on_step=show, display=args.display) as agent:
        print(f"screen: {agent.state['screen']['app']} · {agent.state['screen']['title'][:70]}  display={agent.desktop.display}")
        while agent.state["status"] not in {"done", "blocked", "unverified"}:
            try:
                agent.command("predict")
            except StaleScreen as e:
                try:
                    agent.stale(e)
                except ValueError as stop:
                    print(f"  ✗ {stop}")
                    break
                continue
            d = agent.state["decision"]
            s = agent.state["screen"]
            if args.elements:
                for e in action_space(s["actions"])[0]:
                    print(f"     [{e['index']}] {e['role']:12} {e['label'][:60]!r} {e.get('value', '')[:30]!r} {','.join(e['operations'])}")
            top = sorted(d["probabilities"].items(), key=lambda kv: -kv[1])[:3]
            print(f"{agent.state['elapsed_ms']:>6} ms  {d['operation']:<9} target={d['target']}  conf={d['confidence']:.2f}  jev {d['latency_ms']} ms  {top}")
            if args.choose:
                if input("  Enter to execute, q to stop: ").strip().lower() == "q":
                    break
            try:
                agent.command("act", {"fingerprint": s["fingerprint"]})
            except StaleScreen as e:
                print(f"  ↻ {e}")
                try:
                    agent.stale(e)
                except ValueError as stop:
                    print(f"  ✗ {stop}")
                    break
        st = agent.state
        c = run_costs(st["decisions"], st["text_calls"])
        print(f"{st['elapsed_ms']:>6} ms  {len(st['history'])} actions  {st['status'].upper()}  ({len(st['decisions'])} Spacedive calls, "
              f"{c['jev']['input_tokens']:,} input tokens, {usd(c['total_usd'])})")


if __name__ == "__main__":
    sys.exit(main())
