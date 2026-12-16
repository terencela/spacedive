"""Corrections while it works: what the user says during a running task changes that task.

    "draft a new email"  …(working)…  "send it to Mia"  …  "make the subject Launch notes"

The foreground desktop Agent attaches itself here while it runs (background jobs and routines do not). A final
transcript that arrives while it runs is, in order:

* the task's own sentence again (a late duplicate of the final) → ignored,
* "stop" / "stopp" / "cancel" / "abbrechen" … → the task is stopped,
* anything else → an amendment: queued for the running Agent, which folds it into its goal before its next decision
  (a cached decision is dropped, so the next step uses it), and does not finish while one is waiting.

Right after a task ended (`AUTODO_AMEND_GRACE_S`, default 20 s), a sentence that only makes sense as a follow-up
("send it to Mia", "make the subject …", "actually …", "nein, …") becomes a new task that carries the previous
goal: "draft a new email. Then: send it to Mia". `AUTODO_AMEND=off` turns all of this off.
"""
from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
import weakref
from typing import Any, Callable

_LOCK = threading.Lock()
_ACTIVE: list["weakref.ref[Any]"] = []          # attached agents, newest last
_QUEUE: "weakref.WeakKeyDictionary[Any, list[str]]" = weakref.WeakKeyDictionary()
_LAST: dict[str, Any] = {"goal": "", "ended": 0.0}
_CLOSED: "weakref.WeakSet[Any]" = weakref.WeakSet()  # agents that decided they are done: they take no more notes
BACKGROUND_THREADS = ("job-", "routines", "autodo-prep", "jobs-tick")

STOP = re.compile(r"^\s*(?:(?:ok(?:ay)?|no|nein|hey)[,\s]+)?(?:stop|stopp|halt|cancel|abort|abbrechen|brich\s+ab|hör\s+auf|hoer\s+auf|"
                  r"never\s*mind|vergiss\s+es|lass\s+es|forget\s+it|arr[êe]te(?:[\s-]toi)?|arr[êe]tez|annule[rz]?|stoppe|"
                  r"para|pare|detente|cancela|basta|ferma(?:ti)?|annulla|smettila)(?:\s+(?:it|that|now|please|bitte|jetzt|das|the\s+task))*\s*[.!]*\s*$", re.I)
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
            _remember_unlocked(agent)
        _QUEUE.pop(agent, None)


def _alive(agent: Any) -> bool:
    """Still working and not stopped: a stopped agent keeps its status until its next step, but takes no notes."""
    if agent is None or agent in _CLOSED:
        return False
    if (getattr(agent, "state", {}) or {}).get("status", "ready") not in ("ready", "predicted"):
        return False
    ev = getattr(agent, "cancel", None)
    if isinstance(ev, threading.Event) and ev.is_set():
        return False
    try:
        from spacedive import control

        gen = getattr(agent, "_task_gen", None)
        if isinstance(gen, int) and gen < control.generation():  # a newer command (or a stop) ended its generation
            return False
    except Exception:  # noqa: BLE001
        pass
    return True


def running() -> Any:
    """The newest attached agent that is still working (not done, not blocked, not stopped), else None."""
    with _LOCK:
        for ref in reversed(_ACTIVE):
            a = ref()
            if _alive(a):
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
        if not _alive(agent):
            return False  # it finished or was stopped: the sentence is a new command (or a follow-up), not lost in its queue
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
        _remember_unlocked(agent)
    return True


def _stopped(agent: Any) -> bool:
    ev = getattr(agent, "cancel", None)
    return isinstance(ev, threading.Event) and ev.is_set()


def _remember_unlocked(agent: Any) -> None:
    """The goal a follow-up right after may carry on. A stopped task is never carried on: "no, open Safari instead"
    after a stop is a new command, not the stopped goal again."""
    if _stopped(agent):
        _LAST.update(goal="", ended=0.0)
        return
    state = getattr(agent, "state", {}) or {}
    goal = ". ".join([str(state.get("base_goal") or state.get("goal") or ""), *state.get("amendments", [])])
    _LAST.update(goal=goal, ended=time.monotonic())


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
    """redirect ("stop, do X instead") | add ("also add Y") | fix ("no, the second one") | change (anything else)."""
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


def rejected_target(history: list[dict[str, Any]]) -> list[str]:
    """The on-screen thing the last step picked (its label and element id), for "no, not that one"."""
    for h in reversed(history):
        if h.get("kind") in ("open_app", "key") or h.get("operation") in ("WAIT", "DONE", "BLOCKED", "OPEN_APP", "PRESS_KEY"):
            continue
        out = [str(v) for v in (h.get("action"), h.get("target"), h.get("choice")) if v not in (None, "")]
        if out:
            return out
    return []


def apply(agent: Any) -> list[str]:
    """Fold waiting corrections into agent.state["goal"]; drop the cached decision. Returns the new notes."""
    notes = take(agent)
    if not notes:
        return []
    state = agent.state
    if any(kind(n) == "fix" for n in notes):
        last = rejected_target(state.get("history") or [])
        if last:  # "no, not that one": the thing it just picked is never picked again in this task
            state["rejected"] = sorted({*state.get("rejected", []), *last})
    state.setdefault("base_goal", state["goal"])
    state["amendments"] = [*state.get("amendments", []), *notes]
    state["goal"] = merge(state["base_goal"], state["amendments"])
    agent.last_decision = None
    agent.pending_text = None
    print(f"  ✎ correction: {' / '.join(notes)}", flush=True)
    return notes


# ------------------------------------------------------------------ what the listener calls


# Said alone (after the clean-up below), these stop. Kept short on purpose: "stop the music in Spotify" is a command.
_STOP_ALONE = {
    # English
    "stop", "stop it", "stop that", "stop now", "stop the task", "stop everything", "cancel", "cancel it",
    "cancel that", "abort", "halt", "never mind", "nevermind", "forget it", "freeze", "enough",
    # German
    "stopp", "stop das", "halt stopp", "abbrechen", "brich ab", "abbruch", "hör auf", "hoer auf", "aufhören",
    "aufhoeren", "vergiss es", "lass es", "lass das", "schluss", "genug",
    # French
    "arrête", "arrete", "arrêtez", "arretez", "arrête toi", "arrete toi", "arrête ça", "arrete ca", "stoppe", "annule",
    "annuler", "annulez",
    # Spanish, Portuguese, Italian
    "para", "pare", "parar", "detente", "alto", "cancela", "cancelar", "basta", "ferma", "fermati", "annulla",
    "smettila",
    # Russian, Arabic, Hindi, Chinese, Japanese, Korean
    "стоп", "остановись", "хватит", "отмена", "توقف", "وقف", "قف", "أوقف", "اوقف", "كفى", "إلغاء", "الغاء",
    "रुको", "रुक जाओ", "बंद करो", "बस", "停", "停止", "停下", "别动", "取消", "止めて", "やめて", "ストップ",
    "止まれ", "멈춰", "그만", "정지", "취소",
}
# Around a stop: polite words, a greeting, the assistant's name. Stripped at the start and the end only.
_AROUND = ("hey spacedive", "spacedive", "hey", "ok", "okay", "please", "pls", "bitte", "jetzt", "now", "no", "nein",
           "por favor", "per favore", "s il te plait", "s il vous plait", "stp", "svp", "пожалуйста", "من فضلك", "请",
           "お願い", "제발")


def _plain(text: str) -> str:
    """Lower case, no noise tags, no punctuation (quotes, "…", "。", "!" …), no accents' combining marks on Arabic
    vowels, single spaces. Accented letters stay (ê, ö)."""
    t = re.sub(r"\[.*?\]|\(.*?\)|\*.+?\*", " ", text or "")
    t = unicodedata.normalize("NFC", t.replace("’", "'").lower())
    t = "".join(" " if unicodedata.category(ch)[0] in "PS" or ch in "'-" else ch for ch in t
                if unicodedata.category(ch) != "Mn")
    return " ".join(t.split())


_STOP_PLAIN = {_plain(w) for w in _STOP_ALONE}
# A stop that names the task's own work. Media words (playing, music) are left out on purpose.
_STOP_DOING = re.compile(
    r"^(?:stop|stopp|cancel|abort|quit)\s+(?:typing|clicking|scrolling|drawing|writing|editing|moving|searching|working|"
    r"doing\s+(?:that|this|it))$"
    r"|^(?:hör|hoer)\s+auf\s+(?:zu\s+)?(?:tippen|klicken|scrollen|schreiben|zeichnen|suchen|arbeiten)$"
    r"|^(?:arrête|arrete)\s+(?:de\s+)?(?:taper|cliquer|écrire|ecrire|défiler|defiler)$")
# Everything, background jobs included.
_STOP_ALL = {_plain(w) for w in ("stop everything", "stop all", "cancel everything", "cancel all", "alles stoppen",
                                 "stopp alles", "alles abbrechen", "arrête tout", "arrete tout", "para todo", "ferma tutto")}
# The person takes the mouse back: stop at once, keep the goal so "go on" can pick it up again.
_HAND_BACK = {_plain(w) for w in (
    "i'll take over", "i take over", "i got it", "i've got it", "my turn", "let me drive",
    "let me do it", "give me control", "give me the mouse", "hands off", "i'll do it", "i will do it",
    "ich übernehme", "ich mach das", "ich mache das", "lass mich", "lass mich mal", "gib mir die maus",
    "finger weg", "je prends la main", "je m'en occupe", "laisse moi", "yo me encargo", "déjame", "dejame",
    "ci penso io", "lascia fare a me")}
# Wait without losing the task: stop now, resume with "go on".
_PAUSE = {_plain(w) for w in ("wait", "wait a second", "wait a moment", "hold on", "hold it", "one sec", "one second",
                             "just a sec", "a moment", "pause", "warte", "warte mal", "moment", "einen moment",
                             "kurz warten", "attends", "attendez", "un instant", "espera", "aspetta")}
# Pick a paused or taken-over task up again.
_RESUME = {_plain(w) for w in (
    "go on", "continue", "carry on", "keep going", "go ahead", "resume", "you can continue", "take over again",
    "you can take over", "you can take over again", "back to you", "your turn",
    "weiter", "mach weiter", "weitermachen", "fahr fort", "du kannst weitermachen", "du bist dran",
    "continue s'il te plaît", "continue", "vas y", "sigue", "continúa", "continua", "vai avanti")}
# Stop talking, keep working.
_HUSH = {_plain(w) for w in ("be quiet", "quiet", "shut up", "hush", "silence", "stop talking", "sei still", "ruhe",
                            "sei ruhig", "halt die klappe", "nicht reden", "tais toi", "tais-toi", "silence", "zitto",
                            "silenzio", "stai zitto", "cállate", "callate", "silencio", "闭嘴", "别说了")}
# Mic check: answered at once, never planned.
_HEARING = {_plain(w) for w in ("can you hear me", "do you hear me", "are you there", "are you listening",
                               "hörst du mich", "hoerst du mich", "kannst du mich hören", "kannst du mich hoeren",
                               "bist du da", "tu m'entends", "vous m'entendez", "tu m entends", "mi senti",
                               "mi sente", "me oyes", "me escuchas", "me ouves")}
# Say the last answer again.
_REPEAT = {_plain(w) for w in ("say that again", "say it again", "repeat that", "repeat", "repeat please", "come again",
                              "what did you say", "read that aloud", "read that again", "nochmal", "noch mal",
                              "sag das nochmal", "sag das noch mal", "was hast du gesagt", "wiederhole",
                              "wiederhol das", "répète", "repete", "répète ça", "ripeti", "repite", "repítelo")}
_AROUND_PLAIN = sorted({_plain(w) for w in _AROUND}, key=len, reverse=True)


def _trim_around(s: str) -> str:
    changed = True
    while changed and s:
        changed = False
        for w in _AROUND_PLAIN:
            if s.startswith(w + " ") and s[len(w) + 1:]:
                s, changed = s[len(w) + 1:], True
            elif s.endswith(" " + w) and s[:-len(w) - 1]:
                s, changed = s[:-len(w) - 1], True
    return s


def is_stop(text: str) -> bool:
    """Only a stop said on its own: "Stop.", "Stopp, stopp.", "please stop", "Hey Spacedive, stop", "bitte
    aufhören", "停止。". Never a longer sentence that contains one ("stop the music in Spotify")."""
    s = _trim_around(_plain(text))
    if not s:
        return False
    if s in _STOP_PLAIN or s.replace(" ", "") in _STOP_PLAIN:
        return True
    words = s.split()
    if 2 <= len(words) <= 3 and len(set(words)) == 1 and words[0] in _STOP_PLAIN:  # "stop stop", "stopp stopp stopp"
        return True
    if _STOP_DOING.match(s):  # "stop typing", "hör auf zu klicken": the task's own work, never "stop playing"
        return True
    return bool(STOP.match(text or ""))


def _said(text: str, words: set[str]) -> bool:
    s = _trim_around(_plain(text))
    return bool(s) and s in words


def is_stop_all(text: str) -> bool:
    """"Stop everything": the task and every background job."""
    return _said(text, _STOP_ALL)


def is_hand_back(text: str) -> bool:
    """"I'll take over", "my turn", "ich übernehme": the person drives now. Never a longer sentence ("take over the
    slide title")."""
    return _said(text, _HAND_BACK)


def is_pause(text: str) -> bool:
    """"Wait", "hold on", "Moment": stop acting now, keep the task for "go on"."""
    return _said(text, _PAUSE)


def is_hush(text: str) -> bool:
    """"Be quiet", "sei still": the voice stops; nothing else changes."""
    return _said(text, _HUSH)


def is_hearing_check(text: str) -> bool:
    """"Can you hear me?": answered at once, without a model and without touching a running task."""
    return _said(text, _HEARING)


def is_repeat(text: str) -> bool:
    """"Say that again", "nochmal": the last answer once more."""
    return _said(text, _REPEAT)


# A task stopped by the person (talk key, takeover, "wait", "my turn"): its goal waits here for "go on" or a
# follow-up correction ("no, send it to Mia") within HELD_S.
HELD_S = 60.0
_HELD: dict[str, Any] = {"goal": "", "at": 0.0, "why": ""}


def goal_of(agent: Any) -> str:
    state = getattr(agent, "state", {}) or {}
    return ". ".join(x for x in [str(state.get("base_goal") or state.get("goal") or ""),
                                 *state.get("amendments", [])] if x)


def hold(goal: str, why: str, *, now: float | None = None) -> None:
    """Keep a stopped task's goal for "go on" (why: press | takeover | pause | hand_back)."""
    goal = " ".join((goal or "").split())
    if goal:
        _HELD.update(goal=goal, at=time.monotonic() if now is None else now, why=why)


def hold_running(why: str) -> str:
    """hold() the running task's goal (before it is stopped). Returns the goal kept, or ""."""
    a = running()
    g = goal_of(a) if a is not None else ""
    if g:
        hold(g, why)
    return g


def held(*, now: float | None = None) -> str:
    now = time.monotonic() if now is None else now
    return _HELD["goal"] if _HELD["goal"] and now - _HELD["at"] <= HELD_S else ""


def resume(text: str, *, now: float | None = None) -> str | None:
    """"Go on" after a stop the person caused: the stopped goal, to run again from the current screen. Used once."""
    if not enabled() or running() is not None or not _said(text, _RESUME):
        return None
    goal = held(now=now)
    if not goal:
        return None
    _HELD.update(goal="", at=0.0, why="")
    return f"{goal}. Go on from the current screen; keep what is already done."


def drop_held() -> None:
    _HELD.update(goal="", at=0.0, why="")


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
    if is_stop(text) or is_hand_back(text) or is_pause(text):
        how = "handed_back" if is_hand_back(text) else "paused" if is_pause(text) else "stopped"
        if how != "stopped":
            hold(goal_of(a), how)  # "go on" picks it up again
        if stop is None:
            from spacedive import control

            stop = control.cancel_task
        stop()
        if how == "stopped" and is_stop_all(text):
            try:
                from spacedive import control

                control.stop_all_background()
            except Exception:  # noqa: BLE001
                pass
        return how
    if not offer(text, a):
        return None  # the task finished in the meantime: handled like any sentence after a task
    print(f"  ✎ heard during the task, passed to it: {text}", flush=True)
    return "amended"


def followup(text: str, *, now: float | None = None) -> str | None:
    """Right after a task ended: a follow-up sentence → a goal that carries the previous one. Else None."""
    if not enabled() or running() is not None:
        return None
    now = time.monotonic() if now is None else now
    if is_stop(text) or not FOLLOW_UP.search(text or ""):
        return None
    if _HELD["goal"] and _HELD["why"] == "press" and now - _HELD["at"] <= grace_s():
        # The talk key stopped the task to say this: a correction of that task, from the current screen.
        prev = _HELD["goal"]
        if _norm(prev) != _norm(text):
            drop_held()
            return f"{prev}. Then: {text.strip()} (go on from the current screen; keep what is already done)"
    if not _LAST["goal"] or now - _LAST["ended"] > grace_s():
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
        _HELD.update(goal="", at=0.0, why="")
