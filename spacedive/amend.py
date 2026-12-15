"""Corrections while it works: what the user says during a running task changes that task.

    "draft a new email"  …(working)…  "write it to Andrew"  …  "make the subject Skydive"

The foreground desktop Agent attaches itself here while it runs (background jobs and routines do not). A final
transcript that arrives while it runs is, in order:

* the task's own sentence again (a late duplicate of the final) → ignored,
* "stop" / "stopp" / "cancel" / "abbrechen" … → the task is stopped,
* anything else → an amendment: queued for the running Agent, which folds it into its goal before its next decision
  (a cached decision is dropped, so the next step uses it), and does not finish while one is waiting.

Right after a task ended (`AUTODO_AMEND_GRACE_S`, default 20 s), a sentence that only makes sense as a follow-up
("write it to Andrew", "make the subject …", "actually …", "nein, …") becomes a new task that carries the previous
goal: "draft a new email. Then: write it to Andrew". `AUTODO_AMEND=off` turns all of this off.
"""
from __future__ import annotations

import os
import re
import threading
import time
import weakref
from typing import Any, Callable

_LOCK = threading.Lock()
_ACTIVE: list["weakref.ref[Any]"] = []          # attached agents, newest last
_QUEUE: "weakref.WeakKeyDictionary[Any, list[str]]" = weakref.WeakKeyDictionary()
_LAST: dict[str, Any] = {"goal": "", "ended": 0.0}
_CLOSED: "weakref.WeakSet[Any]" = weakref.WeakSet()  # agents that decided they are done: they take no more notes
BACKGROUND_THREADS = ("job-", "routines", "autodo-prep", "jobs-tick")

STOP = re.compile(r"^\s*(?:(?:ok(?:ay)?|no|nein|hey)[,\s]+)?(?:stop|stopp|halt|cancel|abort|abbrechen|brich\s+ab|hör\s+auf|hoer\s+auf|"
                  r"never\s*mind|vergiss\s+es|lass\s+es|forget\s+it)(?:\s+(?:it|that|now|please|bitte|jetzt|das|the\s+task))*\s*[.!]*\s*$", re.I)
FOLLOW_UP = re.compile(
    r"^\s*(?:(?:no|nein|actually|eigentlich|also|and|und|oh|wait|warte|instead|stattdessen|doch)\b"
    r"|(?:make|change|set|put|write|send|address|add|use|call|title|name|rename)\s+(?:it|the|that|this|them|its)\b"
    r"|(?:mach|mache|änder|ändere|aender|setz|setze|schreib|schreibe|schick|nimm|nenn|benenn)\s+(?:es|das|den|die|ihn|sie|ihm)\b"
    r"|(?:to|an|with|mit)\s+\w+\s*$)", re.I)


def enabled() -> bool:
    return (os.environ.get("AUTODO_AMEND") or "on").strip().lower() not in ("0", "off", "false", "no")


def grace_s() -> float:
    return float(os.environ.get("AUTODO_AMEND_GRACE_S", "20"))


def _norm(text: str) -> str:
    return " ".join((text or "").lower().split()).strip(" .!?,;:")


# ------------------------------------------------------------------ the running task


def attach(agent: Any) -> bool:
    """Called by the Agent when it starts. Background jobs/routines and eager preparation do not take corrections."""
    if not enabled() or threading.current_thread().name.startswith(BACKGROUND_THREADS):
        return False
    with _LOCK:
        _ACTIVE.append(weakref.ref(agent))
        _QUEUE[agent] = []
    return True


def detach(agent: Any) -> None:
    """Called by the Agent when it closes: remembers its goal for a follow-up right after."""
    with _LOCK:
        live = [r for r in _ACTIVE if r() is not None and r() is not agent]
        was = len(live) != len([r for r in _ACTIVE if r() is not None])
        _ACTIVE[:] = live
        if was:
            state = getattr(agent, "state", {}) or {}
            goal = ". ".join([str(state.get("base_goal") or state.get("goal") or ""), *state.get("amendments", [])])
            _LAST.update(goal=goal, ended=time.monotonic())
        _QUEUE.pop(agent, None)


def running() -> Any:
    """The newest attached agent that has not stopped, else None."""
    with _LOCK:
        for ref in reversed(_ACTIVE):
            a = ref()
            if a is not None and a not in _CLOSED and (getattr(a, "state", {}) or {}).get("status") not in ("done", "blocked"):
                return a
    return None


def base_goal(agent: Any) -> str:
    state = getattr(agent, "state", {}) or {}
    return str(state.get("base_goal") or state.get("goal") or "")


def offer(text: str, agent: Any = None) -> bool:
    agent = agent if agent is not None else running()
    text = " ".join((text or "").split())
    if agent is None or not text:
        return False
    with _LOCK:
        if agent in _CLOSED:
            return False  # it just finished: the sentence is a new command (or a follow-up), not lost in its queue
        _QUEUE.setdefault(agent, []).append(text)
    return True


def close_if_idle(agent: Any) -> bool:
    """The agent is about to finish: atomically, either a correction is waiting (False: not done yet) or the agent
    takes no more corrections from now on (True). Without this a sentence offered between the last waiting()
    check and the end of the task was answered "amended" and then dropped with the queue."""
    with _LOCK:
        if _QUEUE.get(agent):
            return False
        _CLOSED.add(agent)
        state = getattr(agent, "state", {}) or {}
        goal = ". ".join([str(state.get("base_goal") or state.get("goal") or ""), *state.get("amendments", [])])
        _LAST.update(goal=goal, ended=time.monotonic())
    return True


def waiting(agent: Any) -> bool:
    with _LOCK:
        return bool(_QUEUE.get(agent))


def take(agent: Any) -> list[str]:
    with _LOCK:
        notes = list(_QUEUE.get(agent) or [])
        if agent in _QUEUE:
            _QUEUE[agent] = []
    return notes


# What kind of change a correction is. The wording the next decision sees depends on it.
_LEAD = r"^\s*(?:(?:ok(?:ay)?|hey|oh|wait|warte)[,\s]+)*"
REDIRECT = re.compile(
    _LEAD + r"(?:(?:no|nein|nope)[,.!\s]+)?(?:stop|stopp|halt|cancel|abbrechen|hör\s+auf|hoer\s+auf)\b[,.!;:\s]+(?=\S)"
    r"|\b(?:instead|stattdessen|lieber)\b", re.I)
ADD = re.compile(_LEAD + r"(?:and\s+)?(?:also|additionally|plus|und\s+auch|auch\s+noch|außerdem|ausserdem|zusätzlich)\b"
                 r"|" + _LEAD + r"(?:and\s+)?add\b(?!\s+(?:it|that|this|them)\s+(?:to|in))", re.I)
FIX = re.compile(_LEAD + r"(?:no|nein|nope|not\s+(?:that|this)|nicht\s+(?:das|den|die|so)|wrong|falsch)\b", re.I)
_REDIRECT_HEAD = re.compile(
    _LEAD + r"(?:(?:no|nein|nope)[,.!\s]+)?(?:stop|stopp|halt|cancel|abbrechen|hör\s+auf|hoer\s+auf)\b[,.!;:\s]*", re.I)
_INSTEAD = re.compile(r"[,\s]*\b(?:instead|stattdessen|lieber)\b[,\s]*", re.I)


def kind(note: str) -> str:
    """redirect ("stop, do X instead") | add ("also add Y") | fix ("no, the other one") | change (anything else)."""
    if REDIRECT.search(note or ""):
        return "redirect"
    if ADD.search(note or ""):
        return "add"
    if FIX.search(note or ""):
        return "fix"
    return "change"


def instruction(note: str) -> str:
    """The new instruction itself, for the pill: "stop, open Safari instead" → "open Safari"."""
    t = " ".join((note or "").split())
    if kind(t) == "redirect":
        t = _INSTEAD.sub(" ", _REDIRECT_HEAD.sub("", t)).strip(" ,.;:!") or t
    return t


def _line(note: str) -> str:
    k = kind(note)
    if k == "redirect":
        return f"- New instruction, replaces the request where they differ (go on from the current screen): {note}"
    if k == "add":
        return f"- In addition (keep doing the request too): {note}"
    if k == "fix":
        return f"- Correction of the last step (it picked the wrong thing; pick the right one): {note}"
    return f"- {note}"


def merge(base: str, notes: list[str]) -> str:
    """The goal the next decision sees: the original request, then the changes, newest last."""
    if not notes:
        return base
    lines = "\n".join(_line(n) for n in notes)
    return (f"{base}\nChanges the user said while you were working (newest last; they refine the request above and "
            f"win where they conflict; keep what is already done):\n{lines}")


def apply(agent: Any) -> list[str]:
    """Fold waiting corrections into agent.state["goal"]; drop the cached decision. Returns the new notes."""
    notes = take(agent)
    if not notes:
        return []
    state = agent.state
    state.setdefault("base_goal", state["goal"])
    state["amendments"] = [*state.get("amendments", []), *notes]
    state["goal"] = merge(state["base_goal"], state["amendments"])
    agent.last_decision = None
    agent.pending_text = None
    print(f"  ✎ correction: {' / '.join(notes)}", flush=True)
    return notes


# ------------------------------------------------------------------ what the listener calls


def is_stop(text: str) -> bool:
    return bool(STOP.match(text or ""))


def same_task(text: str) -> bool:
    """The running task's own sentence (a late or repeated final of the same utterance)."""
    a = running()
    return a is not None and bool(_norm(text)) and _norm(text) == _norm(base_goal(a))


def intercept(text: str, *, stop: Callable[[], Any] | None = None) -> str | None:
    """A final transcript while a task runs. Returns "same" | "stopped" | "amended", or None (no task running)."""
    if not enabled() or not (text or "").strip():
        return None
    a = running()
    if a is None:
        return None
    if same_task(text):
        return "same"
    if is_stop(text):
        if stop is None:
            from spacedive import control

            stop = control.cancel_task
        stop()
        return "stopped"
    if not offer(text, a):
        return None  # the task finished in the meantime: handled like any sentence after a task
    print(f"  ✎ heard during the task, passed to it: {text}", flush=True)
    return "amended"


def followup(text: str, *, now: float | None = None) -> str | None:
    """Right after a task ended: a follow-up sentence → a goal that carries the previous one. Else None."""
    if not enabled() or running() is not None or not _LAST["goal"]:
        return None
    now = time.monotonic() if now is None else now
    if now - _LAST["ended"] > grace_s() or is_stop(text) or not FOLLOW_UP.search(text or ""):
        return None
    prev = _LAST["goal"]
    if _norm(prev) == _norm(text):
        return None
    _LAST["ended"] = 0.0  # used once
    return f"{prev}. Then: {text.strip()}"


def reset() -> None:
    """Tests."""
    with _LOCK:
        _ACTIVE.clear()
        _QUEUE.clear()
        _CLOSED.clear()
        _LAST.update(goal="", ended=0.0)
