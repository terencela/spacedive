"""Spacedive: speak to your Mac.

    spacedive                               # everyday: hold § (left of 1) or ⌃Space, live pill, release to finish
    spacedive stop                          # stop every running Spacedive and its helpers
    uv run spacedive                     # the same listener from a checkout
    uv run spacedive --shortcut --quiet  # same (what `autodo` runs)
    uv run spacedive --always-on         # open mic, every utterance is a command (dev)
    uv run spacedive --ptt               # press Enter to talk, Enter to stop
    uv run spacedive --text "open chrome and go to youtube"      # no mic
    uv run spacedive --text "..." --dry-run                        # plan only
    spacedive --dry-run "open my Downloads"                       # plan on the real screen, show, post nothing
    spacedive demo                                                 # scripted dry run, no key needed
    spacedive rules [delete N | pause [N] | resume [N]]            # spoken rules ("whenever I open Slack, …")
    uv run spacedive --goal "Open Safari and search for …"  # tool loop, no mic
"""
from __future__ import annotations

import argparse
import dataclasses
import os
import queue
import re
import subprocess
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable

import numpy as np

from spacedive.act import actions
from spacedive import config, fast, lang, trail
from spacedive.brain import guard
from spacedive.brain.brain import Brain, Plan, split_compound
from spacedive.brain import brain as brain_mod
from spacedive.voice.overlay import NullOverlay
from spacedive.brain.persona import flavor
from spacedive.voice.tts import Speaker

OVERLAY = NullOverlay()  # replaced with a real Overlay in run_voice unless --no-overlay

SOUND_START = "/System/Library/Sounds/Tink.aiff"
SOUND_STOP = "/System/Library/Sounds/Pop.aiff"
SOUND_FAIL = "/System/Library/Sounds/Basso.aiff"
SOUND_DONE = "/System/Library/Sounds/Glass.aiff"
# FEEDBACK=ding (default): chime when an action completes, no speech. FEEDBACK=voice: spoken butler replies.
FEEDBACK = os.environ.get("FEEDBACK", "ding")
IDLE_LABEL = "Listening"


def _caption(text: str) -> None:
    """Show the reply as a caption above the Dock (AUTODO_CAPTIONS=0 turns it off)."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            b.caption(text)
    except Exception:  # noqa: BLE001
        pass


def _barge_in(speaker) -> None:
    if speaker is not None:
        was = speaker.speaking()
        speaker.interrupt()  # also when the reply is still being made (no sound yet): it must not start afterwards
        if was:
            print("  ✋ barge-in: stopped speaking", flush=True)
    _caption("")


def ding(path: str) -> None:
    subprocess.Popen(["afplay", "-v", "0.4", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


_DESKTOP = None

# "Where is …" / "how do I …" questions: show, don't click. These go to the tool loop's point action.
WHERE_QUESTION = re.compile(r"^\s*(wo\s+(ist|sind|finde|stelle|kann)|where\s+(is|are|do|can)|how\s+do\s+i|wie\s+(mache|kann|stelle|finde))\b", re.I)


# Default desktop: accessibility helper AX + Spacedive decision loop (see agent.py / macos_control.py).
# Set TASK_DRIVER=browser for Chrome CDP only.
TASK_DRIVER = os.environ.get("TASK_DRIVER", "desktop")


SELLER_MESSAGE = os.environ.get("SELLER_MESSAGE", "Hi! Is this still available?")


STEP_HOOKS: list[Callable[[str, dict], Any]] = []  # called with (line, step) for each step a screen task takes
REPLY_HOOKS: list[Callable[[str], Any]] = []  # called with each reply line before it is shown or spoken
LAST_TASK: dict[str, Any] = {}  # how the last screen task ended: status, steps, elapsed_ms, error


def run_task(goal: str, speaker: Speaker | None = None, start_url: str | None = None, recommend: bool = False,
             message: str | None = None) -> str:
    """Run a screen task; moving the mouse during it takes the screen back (the task stops)."""
    from spacedive import amend, control

    thread = threading.current_thread().name

    def took_over() -> None:
        print("  ⇠ mouse moved: you took over, task stopped")
        amend.hold(goal, "takeover")  # "go on" picks it up again from the current screen
        stop = getattr(control, "stop_for_takeover", None)  # a background job stops only itself
        if stop is not None:
            stop(thread)
        else:
            control.cancel_task()
        _buddy_call("pause")  # the companion turns amber and still

    with control.takeover_watch(on_takeover=took_over) as watch:
        result = _run_task(goal, speaker, start_url, recommend, message)
    return lang.t("Du hast übernommen. Sag „weiter“, dann mache ich weiter.",
                  "You took over. Say go on and I'll continue.") if watch.fired else result


def _run_task(goal: str, speaker: Speaker | None = None, start_url: str | None = None, recommend: bool = False,
              message: str | None = None) -> str:
    """Multi-step goal: Spacedive decision loop + accessibility helper AX for desktop
    (default TASK_DRIVER=desktop). TASK_DRIVER=browser drives Chrome over CDP like the stock browser loop."""
    global _DESKTOP
    from spacedive.act.agent import describe_step

    goal = _with_circle(goal)  # circled something while talking: that region is part of the task
    from spacedive import safety

    safety.task_goal(goal)  # what it names stays visible when screen text is scrubbed (spacedive/scrub.py)

    if speaker and FEEDBACK == "voice":
        speaker.say(flavor("Working on it."), kind="chatter")
    else:
        ding(SOUND_START)

    def show(step: dict) -> None:
        line = describe_step(step["action"], step["operation"], step["text"])
        print(f"  ▶ {line}")
        OVERLAY.set("thinking", f"{step['step']}. {line}")
        _buddy_feed("step", step)  # the menu-bar panel: "Clicked Send  1.1 s"
        for hook in list(STEP_HOOKS):  # the MCP server reports each step as progress
            try:
                hook(line, step)
            except Exception:  # noqa: BLE001  (a listener never stops the task)
                pass

    if TASK_DRIVER != "browser" and WHERE_QUESTION.search(goal):
        from spacedive.act.tool_loop import run_tool_loop

        OVERLAY.set("thinking", lang.t("Ich zeige es dir …", "Showing you …"))
        result = run_tool_loop(goal, quiet=True)
        return lang.t("Da.", "There.") if result["status"] == "done" else lang.t("Das habe ich nicht gefunden.", "I couldn't find that.")

    if TASK_DRIVER == "browser":
        from spacedive.modes.web import WebAgent

        agent_cm = WebAgent(goal, url=start_url, display=os.environ.get("AGENT_DISPLAY") or None, on_step=show)
    else:
        from spacedive import prep
        from spacedive.act.agent import Agent

        _DESKTOP = prep.shared_desktop()  # the same Desktop the eager preparation observed (same node ids)
        from spacedive.act import dry as dry_desktop, run_mode

        # Dry run (spacedive/act/run_mode.py): the real screen is read and the step planned; nothing is posted.
        agent_cm = Agent(goal, desktop=dry_desktop.DryDesktop(_DESKTOP) if run_mode.dry() else _DESKTOP, on_step=show)
        agent_cm.on_plan = lambda steps: _buddy_feed("plan", steps)  # planned steps show as pending rows
    from spacedive import control, prep

    with agent_cm as agent, prep.task_running():
        control.register(agent)
        try:
            for st in agent.run():
                if control.cancelled():
                    print("  ■ task stopped")
                    return lang.t("Gestoppt.", "Stopped.")
        except Exception as e:  # noqa: BLE001
            from spacedive import applog, local
            from spacedive.act import synth

            if isinstance(e, synth.Stopped) or control.cancelled():  # Stop, Esc or the talk key mid-step
                print("  ■ task stopped", flush=True)
                return lang.t("Gestoppt.", "Stopped.")
            print("  ! " + applog.error("task", "task failed", e), flush=True)
            if isinstance(e, local.LocalDecisionError):
                return "The local model was not sure. I stopped and clicked nothing."
            if isinstance(e, local.LocalOnlyError):
                return "Local mode: that needs the internet, so I stopped."
            said = stop_reason(e)
            if said:
                return said
            return failure_line(e) or "I couldn't finish that."
        st = agent.state
        LAST_TASK.clear()
        LAST_TASK.update(status=st.get("status"), steps=len(st.get("history") or []), elapsed_ms=st.get("elapsed_ms") or 0,
                         error=str(st.get("last_error") or ""))
        if getattr(agent.desktop, "dry", False):
            from spacedive.act import dry as dry_desktop

            return dry_desktop.summary(agent.desktop.planned) if st["status"] != "done" or agent.desktop.planned else \
                lang.t("Probelauf: schon erledigt, nichts zu tun.", "Dry run: already done, nothing to do.")
        from spacedive.brain.costs import run_costs, usd

        reply = "Done." if st["status"] == "done" else (
            lang.t("Ich glaube, es ist erledigt. Bitte kurz prüfen.", "I think it's done. Please check.")
            if st["status"] == "unverified" else stop_reason(st.get("last_error")) or "I couldn't finish that.")
        if recommend and TASK_DRIVER == "browser" and st["status"] == "done":
            try:
                rec = agent.recommend()
                OVERLAY.set("done", f"★ {rec['summary']}", revert_after=8.0)
                reply = rec["spoken"]
                if message:
                    OVERLAY.set("thinking", f"✉ {message}")
                    sent = agent.message_seller(message)
                    reply += " I've messaged the seller." if sent["status"] == "done" else " I couldn't send the message."
            except Exception as e:  # noqa: BLE001
                print(f"  ! recommendation: {e}")
                reply = "I found results but couldn't pick one."
        c = run_costs(st["decisions"], st["text_calls"])
        print(f"  {st['elapsed_ms']} ms  {len(st['history'])} actions  {st['status']}  ({c['jev']['requests']} Spacedive calls, {usd(c['total_usd'])})")
        return reply




def execute(plan: Plan, dry: bool = False, speaker: Speaker | None = None, commanded: bool = False) -> str:
    """Run the plan. Returns the short spoken confirmation."""
    from spacedive import scope

    if plan.action in ("task", "none", "no_model") and scope.outside(plan.utterance or ""):
        return scope.line()  # not in this build: one plain line, never the click loop
    if plan.action == "no_model":  # no key, no ChatGPT plan, no Gemini key yet (spacedive/brain/providers.no_model)
        from spacedive.brain import providers

        return providers.no_model_line()
    plan = guard.reroute(plan)  # every path (text, voice, partials) gets the same screen guard
    from spacedive.act import run_mode

    dry = dry or run_mode.dry()  # Settings → Mode: Dry run plans and shows, posts nothing
    a = plan.args
    act = plan.action
    if act in ("office_excel", "office_powerpoint") and not re.search(r"\bq3\b", plan.utterance or "", re.I):
        act = "task"  # the Q3 demo jobs run only when Q3 is named; any other Office command goes through the general loop
    if act == "stop":
        return "__stop__"
    if plan.utterance:
        lang.heard(plan.utterance)  # every path (text, voice, mid-sentence partials) ends here: reply in that language
    from spacedive.modes import draw

    if draw.enabled() and plan.utterance.strip():
        # Spacedive for BimCraft: every request is a drawing request; the drawing planner says if it is not.
        if dry:
            return f"[dry] draw: {plan.utterance}"
        OVERLAY.set("thinking", lang.t("Zeichne …", "Drawing …"))
        try:
            say = draw.handle(plan.utterance)
        finally:
            OVERLAY.hide()  # the pill must never stay on screen after the drawing is done
        return say
    if (act == "task" or (act == "none" and commanded)) and plan.utterance.strip() and os.environ.get("SPACEDIVE_ROUTER", "1") != "0":
        # One Spacedive for everything: the router sends the command to browser, drawing, an MCP program … or back here.
        from spacedive import router

        if dry:
            # Dry run: a screen task is planned on the real screen and shown with the buddy; nothing is posted.
            route = "desktop" if plan.args.get("screen_only") else router.decide(plan.utterance, router.available_routes())
            if route != "desktop":
                return f"[dry] route: {route}"
            with run_mode.forced("dry_run"):
                return "[dry] " + run_task(plan.utterance, speaker)
        OVERLAY.set("thinking", "…")
        try:
            # screen_only (spacedive/brain/settle.py): the phrase checks run, the route model does not; the page in front
            said = router.handle(plan.utterance, screen=True) if plan.args.get("screen_only") else router.handle(
                plan.utterance, intent=act, speaker=speaker)
        except Exception as e:  # noqa: BLE001  (a failing route must not kill the listener)
            print(f"  ! route failed: {e}")
            said = lang.t("Das hat nicht geklappt.", "That didn't work.")
        finally:
            OVERLAY.hide()
        if said is not None:
            return said
        if act == "none":  # the router says it is a real screen task although the first pass did not
            return run_task(plan.utterance, speaker)
        if act == "task" and plan.confidence < config.ACTION_MIN_CONFIDENCE:
            # A route (script, document …) could not do it: the screen loop with the same goal, never "not sure".
            return run_task(plan.utterance, speaker)
    if act == "none":
        return ""
    if plan.confidence < config.ACTION_MIN_CONFIDENCE:
        return "Not sure what you meant."
    if dry:
        return f"[dry] {plan}"
    if act == "task":
        site = plan.answers.get("site", {}).get("choice") if plan.answers else None
        return run_task(plan.utterance, speaker, start_url=actions.SITES.get(site) if site else None,
                        recommend=bool(a.get("recommend")) or bool(a.get("message_seller")),
                        message=SELLER_MESSAGE if a.get("message_seller") else None)
    if a.get("in_app"):
        # One bring-forward. Never loop activate.
        if not actions.focus_app(a["in_app"], timeout=3.0):
            return f"I couldn't bring up {a['in_app']}."
        time.sleep(0.2)
    # Keys go only to the app that holds the keyboard now, before an approval card is shown (spacedive/act/actions.keys_reach).
    target = actions.frontmost_pid() if act in ("new_item", "type_text", "shortcut") else None
    if act == "new_item":
        with actions.keys_for(target):
            actions.press({"tab": "new_tab", "window": "new"}.get(a.get("kind", "item"), "new"))
        title = a.get("title")
        if title:
            time.sleep(0.45)
            with actions.keys_for(target):
                actions.type_text(title)
            return f"New {title}."
        return "Done."
    if act == "open_app":
        if a["app"] == "none":
            return "I don't see that app."
        # One activate + wait until frontmost so the next compound step lands here.
        if not actions.focus_app(a["app"], timeout=3.5):
            if not actions.open_app(a["app"]):  # no app by that name (or two that tie): nothing opened
                return lang.t(f"Ich konnte {a['app']} nicht öffnen.", f"I couldn't open {a['app']}.")
            time.sleep(0.5)
        return f"Opening {a['app']}."
    if act in ("open_website", "web_search"):
        from spacedive import local

        if not local.web_allowed():
            return "Local mode: websites are off. SPACEDIVE_LOCAL_WEB=1 turns them on."
    if act == "open_website":
        site = (a.get("site") or "").lower()
        if site == "google" or (a.get("url") or "").startswith("https://www.google.com"):
            from spacedive.modes.browser_search import open_google

            return open_google()
        if actions.open_url(a["url"]) is False:  # the user said no to opening it (installer, script, file:)
            return lang.t("Nicht geöffnet.", "I didn't open it.")
        return f"Opening {a['site'].replace('_', ' ')}."
    if act == "web_search":
        if (a.get("engine") or "google") == "google":
            from spacedive.modes.browser_search import google_search

            # One Chrome activate → Google → fill query. No second focus_app.
            return google_search(a["query"])
        actions.web_search(a["engine"], a["query"])
        return f"Searching {a['engine'].replace('_', ' ')} for {a['query']}."
    if act == "type_text":
        if not instant_allowed("type", a["text"]) or (a["submit"] and not instant_allowed(
                "key", "Return", keys=("enter", None))):
            return lang.t("Nicht freigegeben.", "Not approved.")
        with actions.keys_for(target):
            actions.type_text(a["text"])
            if a["submit"]:
                actions.press("enter")
        return "Done."
    if act == "shortcut" and a.get("combo"):  # "press command K": exactly the keys the user named, in the front app
        if not instant_allowed("key", a.get("label") or "+".join([*a["combo"][1], a["combo"][0]]),
                               keys=(a.get("label") or "chord", (a["combo"][0], list(a["combo"][1])))):
            return lang.t("Nicht freigegeben.", "Not approved.")
        with actions.keys_for(target):
            actions.press_keys(a["combo"][0], a["combo"][1])
        return a.get("label") or "Done."
    if act == "shortcut":
        if not instant_allowed("key", a["shortcut"].replace("_", " "), keys=(a["shortcut"], None)):
            return lang.t("Nicht freigegeben.", "Not approved.")
        with actions.keys_for(target):
            actions.press(a["shortcut"])
        if a["shortcut"].startswith("chord:"):
            return lang.t("Gedrückt.", "Pressed.")
        return a["shortcut"].replace("_", " ").capitalize() + "."
    if act == "scroll":
        actions.scroll(a["direction"], a["amount"])
        return ""
    if act == "volume":
        return actions.volume(a["op"])
    if act == "media":
        actions.media(a["op"])
        return ""
    if act == "screenshot":
        actions.screenshot()
        return "Screenshot saved to the desktop."
    if act == "open_folder":
        actions.open_folder(a["folder"])
        return f"Opening {a['folder']}."
    if act == "system":
        said = (plan.utterance or "").lower()
        need = {"toggle_dark_mode": ("dark", "light", "dunkel", "hell"), "empty_trash": ("trash", "papierkorb", "bin")}.get(a.get("op"))
        if need and not any(w in said for w in need):
            return "I didn't do that: say it with the exact words (dark mode, empty the trash)."
        return actions.system(a["op"])
    return ""


def stop_reason(err: Any) -> str:
    """A task that stopped itself for a reason the person should hear ("Stopped: going back and forth between two
    steps.", a password field that can't be hidden, a model reply that can't be read): that line, else ""."""
    text = " ".join(str(err or "").split())
    return text[:200] if text.startswith("Stopped:") else ""


def instant_allowed(kind: str, label: str, *, keys: tuple | None = None) -> bool:
    """Typing or keys from a quick command pass the same safety check as the screen agent's steps: a terminal
    command, Return in a chat, ⌘Q, a read-only app or pause everything ask or are refused."""
    try:
        from spacedive import broker
        from spacedive.act import actions

        app = actions.frontmost_app()
        return bool(broker.get().check(kind, label, app=app, detail=label if kind == "type" else "", keys=keys))
    except Exception as e:  # noqa: BLE001  (no broker: the earlier behaviour, but logged)
        print(f"  ! safety check unavailable: {e}", flush=True)
        return True


_LAST_REPLY: list[str] = [""]  # "say that again"


def keep_caption(line: str, spoken: float) -> bool:
    """A long answer keeps its caption until it has been said (plus 1.5 s to finish reading)."""
    try:
        from spacedive.pointer import buddy

        want = spoken + 1.5
        if want <= buddy.caption_secs(line):
            return False
        b = buddy.get()
        return bool(b.available and b.caption(line, secs=min(want, 120.0)))
    except Exception:  # noqa: BLE001
        return False


def heard_own_voice(speaker: Any, text: str) -> bool:
    """Open-mic modes: a transcript that is our own reply coming back through the speakers."""
    check = getattr(speaker, "is_echo", None)
    try:
        return bool(check is not None and check(text))
    except Exception:  # noqa: BLE001
        return False


OPENERS = ("open_app", "open_website")  # a compound's later parts happen inside what these opened


def _failed(reply: str) -> bool:
    return reply in ("That failed.", "Not sure what you meant.", "I don't see that app.", "I didn't open it.",
                     "Nicht geöffnet.") or reply.startswith(("I couldn't", "Ich konnte"))


_DELIVERED: list[tuple[str, str, float]] = [("", "", 0.0)]  # (words, reply, when) of the last reply delivered
ONCE_WINDOW_S = 6.0


def once_per_turn(utterance: str, reply: str, now: float | None = None) -> bool:
    """True when this exact reply to these exact words was delivered a moment ago (a second path of the same turn):
    one turn shows and speaks one reply. Records this one otherwise."""
    now = time.monotonic() if now is None else now
    key = (" ".join(str(utterance).lower().split()), " ".join(str(reply).split()))
    words, said, at = _DELIVERED[0]
    if key[0] and (words, said) == key and now - at < ONCE_WINDOW_S:
        return True
    _DELIVERED[0] = (key[0], key[1], now)
    return False


def deliver(speaker: Speaker | None, utterance: str, reply: str, dry: bool = False) -> None:
    """Every listening mode ends here: print, caption under the pointer, speak (spacedive.voice.talk decides), else chime."""
    for hook in list(REPLY_HOOKS):  # the MCP server returns the reply to the agent that asked
        try:
            hook(reply)
        except Exception:  # noqa: BLE001
            pass
    if not reply or reply == "__stop__" or reply.startswith("ignored:") or reply.startswith("[dry]"):
        if reply.startswith("[dry]"):
            print(f"  ◀ {reply}")
        return
    already = bool(getattr(reply, "spoken", False))  # spoken while it was written (spacedive/modes/quick.py)
    if not dry and once_per_turn(utterance, str(reply)):
        print("  · same reply for the same words again: not repeated", flush=True)
        return
    line = flavor(reply) if (not dry and FEEDBACK == "voice" and not already) else reply
    print(f"  ◀ {line}")
    if dry:
        return
    _LAST_REPLY[0] = line
    _caption(line)
    from spacedive.voice import talk

    kind = "fail" if _failed(reply) else talk.kind_for(utterance, reply)
    try:
        if already:
            spoken = len(line) * 0.06  # about how long it plays (the caption stays that long)
        else:
            spoken = (lang.speak(speaker, line, kind=kind) or 0.0) if (speaker is not None and FEEDBACK == "voice") else 0.0
    except Exception as e:  # noqa: BLE001  (speech never takes the reply down: the caption is there, the chime plays)
        from spacedive import applog

        print("  ! " + applog.error("speak", "reply not spoken", e), flush=True)
        spoken = 0.0
    if not spoken:
        ding(SOUND_FAIL if kind == "fail" else SOUND_DONE)
    else:
        keep_caption(line, float(spoken))
    try:
        from spacedive import applog

        applog.info("turn", f"heard {utterance[:200]!r} -> {line[:300]!r} ({kind}, "
                            f"{'spoken' if spoken else 'not spoken'})")
    except Exception:  # noqa: BLE001  (logging never takes a reply down)
        pass


def _pill_hide() -> None:
    """Hide only the top pill (the companion keeps its own state)."""
    try:
        getattr(OVERLAY, "pill_hide", OVERLAY.hide)()
    except Exception:  # noqa: BLE001
        pass


def failure_line(exc: BaseException) -> str | None:
    """A plain line for a failure the user can act on: the key (missing, refused, out of credit) or no network.
    None for anything else."""
    import httpx

    try:
        line = key_problem(exc)
    except Exception:  # noqa: BLE001
        line = None
    if line:
        return line
    if isinstance(exc, httpx.TransportError):
        return lang.t("Ich erreiche das Modell gerade nicht. Ist das Internet da?",
                      "I can't reach the model right now. Is the internet on?")
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
        return lang.t("Das Modell ist gerade überlastet. Gleich nochmal versuchen.",
                      "The model is busy right now. Try again in a moment.")
    if isinstance(exc, PermissionError):
        return str(exc)
    try:  # provider trouble (5xx, timeout, "HTTP nnn", the ChatGPT plan's own reason): one plain sentence (spacedive/apikey.py)
        from spacedive import apikey

        return apikey.explain(exc, again=True) or None
    except Exception:  # noqa: BLE001
        return None


def handle(brain: Brain, speaker: Speaker, utterance: str, dry: bool, depth: int = 0, plan: Plan | None = None,
           outcome: dict | None = None) -> bool:
    """Returns False when the user asked to stop. `outcome` (a part of "open X and …"): gets "failed" and, with
    "more" set, a failed open says the rest was left undone."""
    from spacedive import control, safety

    if depth == 0 and safety.paused():  # pause everything (the panel's switch): one line, nothing runs
        deliver(speaker, utterance, safety.PAUSED_LINE, dry)
        return True
    if depth == 0:
        control.new_task()
        lang.heard(utterance)
        trail.record("heard", utterance)  # the local trail for Report a Problem (spacedive/trail.py)
        from spacedive.voice import talk

        talk.last_route = None
        # -- instant keys (spacedive/fast): "up", "3 times up", "game mode on" — no model, before the router
        quick = fast.on_final(utterance, dry=dry)
        if quick is not None:
            print(f"  ⚡ {quick}" if quick else "  ⚡ (game)")
            trail.record("result", quick or "(game)", action="instant")
            return True
        # -- end instant keys
        from spacedive import scope

        if scope.outside(utterance):  # not in this build: one plain line, no model call
            deliver(speaker, utterance, scope.line(), dry)
            return True
        from spacedive import read_aloud

        if read_aloud.wants_copy(utterance):  # "copy the answer": the last reply, in full, on the clipboard
            last = _LAST_REPLY[0]
            deliver(speaker, utterance, read_aloud.copy_reply(last), dry)
            _LAST_REPLY[0] = last  # "Copied." is not the answer: asking again copies the answer again
            return True
        said = read_aloud.handle(utterance)  # "read this aloud": the selected text, spoken as data, never run
        if said is not None:
            talk.last_route = "answer"
            trail.record("result", "selection read aloud", action="read_aloud", chars=len(said))
            deliver(speaker, utterance, said, dry)
            return True
        from spacedive import rules

        heard = rules.hear(utterance)  # "whenever I open Slack, …", "yes" to save it, "what rules do I have", a phrase
        if heard is not None and not heard.goal:
            trail.record("result", "rules", action="rules")
            if heard.say:
                deliver(speaker, utterance, heard.say, dry)
            return True
        if heard is not None:  # a phrase rule: its goal runs instead, on the same path as anything said
            print(f"  ⇢ rule {heard.rule.id if heard.rule else ''}: {heard.goal}", flush=True)
            utterance = heard.goal
    OVERLAY.set("thinking", f"{utterance}")
    plan = plan or brain.evaluate(utterance)
    plan = guard.reroute(plan)  # a named shortcut or on-screen field keeps the command on the screen in front
    print(f"  → {plan}")
    trail.record("route", plan.action, app=plan.args.get("app") or plan.args.get("in_app"), confidence=plan.confidence)
    # A screen task stays whole: the click loop does its steps in order and keeps their context. Split, "confirm"
    # alone or "go to Settings" alone lost it (real-screen run: "…command K and go to Settings" opened System Settings).
    if plan.args.get("compound") and depth == 0 and plan.action != "task":
        parts = split_compound(utterance)
        if len(parts) > 1:
            print(f"  compound: {parts}")
            if len(parts) == 2:  # "go to LinkedIn and search for X": straight to the results page, one tab, one step
                site = brain_mod.site_in(parts[0]) if not _SEARCH_PART.match(parts[0]) else None
                url = search_on(parts[1], site or "")
                if url:
                    print(f"  ⚡ site search: {url}")
                    if not dry:
                        actions.open_url(url)
                    return True
            opened = False  # an earlier part opened a site or an app: later vague parts happen inside it
            opened_site = ""
            for i, p in enumerate(parts):
                if control.cancelled():
                    print("  ■ stopped before: " + p)
                    return True
                quick_url = search_on(p, opened_site)
                if quick_url:  # "search for X" right after opening a site with its own search page: one step
                    print(f"  ⚡ site search: {quick_url}")
                    if not dry:
                        actions.open_url(quick_url)
                    opened = True
                    continue
                sub = brain.evaluate(p)
                sub = inside_opened(sub, opened)
                out: dict = {"more": i + 1 < len(parts)}
                if not handle(brain, speaker, p, dry, depth=1, plan=sub, outcome=out):
                    return False
                if sub.action in OPENERS and out.get("failed"):
                    # "open Fooo and write hello": Fooo did not open, so "write hello" would land in whatever is in front
                    left = parts[i + 1:]
                    print(f"  ■ {p!r} did not open: left undone: {left}", flush=True)
                    trail.record("result", "rest left undone", action="compound", left=len(left))
                    return True
                opened = opened or sub.action in OPENERS
                if sub.action == "open_website":
                    opened_site = sub.args.get("site") or ""
                time.sleep(0.35)  # let the previous app/page come up
            return True
    try:
        reply = execute(plan, dry, speaker)
    except Exception as e:  # noqa: BLE001
        reply = "That failed."
        print(f"  ! {e}")
        trail.record("error", f"{plan.action}: {type(e).__name__}: {e}")
    trail.record("result", reply if isinstance(reply, str) else "", action=plan.action, ok=not _failed(reply))
    if reply == "__stop__":
        if FEEDBACK == "voice":
            speaker.say(flavor("Bye."), kind="chatter")
        else:
            ding(SOUND_STOP)
        return False
    failed = _failed(reply)
    if outcome is not None:
        outcome["failed"] = failed
        if failed and outcome.get("more") and plan.action in OPENERS and isinstance(reply, str):
            reply = reply + lang.t(" Den Rest habe ich gelassen.", " So I left the rest.")
    if plan.action == "task" and plan.confidence >= config.ACTION_MIN_CONFIDENCE and not dry:
        OVERLAY.set("error" if failed else "done", f"Task: {utterance}  ·  {reply}", revert_after=3.0)
    if reply:
        deliver(speaker, utterance, reply, dry)
    elif plan.action != "none" and not dry:
        ding(SOUND_DONE)
    if plan.action == "none":
        OVERLAY.set("idle", f"Not a command: {utterance}", revert_after=2.5)
    elif failed:
        OVERLAY.set("error", f"{describe(plan)}  ·  {reply}", revert_after=3.0)
    else:
        OVERLAY.set("done", describe(plan), revert_after=2.5)
    return True


def describe(plan: Plan) -> str:
    """Short human label for the overlay, e.g. 'Open Google Chrome'."""
    a = plan.args
    act = plan.action
    return {
        "open_app": lambda: f"Open {a.get('app')}",
        "open_website": lambda: f"Open {a.get('site', '').replace('_', ' ')}",
        "web_search": lambda: f"Search {a.get('engine', '').replace('_', ' ')}: {a.get('query')}",
        "type_text": lambda: f"Type “{a.get('text')}”" + (" ⏎" if a.get('submit') else ""),
        "new_item": lambda: f"New {a.get('kind', 'item')}" + (f" “{a['title']}”" if a.get('title') else ""),
        "shortcut": lambda: a.get("shortcut", "").replace("_", " ").capitalize(),
        "scroll": lambda: f"Scroll {a.get('direction')} ({a.get('amount')})",
        "volume": lambda: f"Volume {a.get('op')}",
        "media": lambda: f"Media {a.get('op', '').replace('_', '/')}",
        "screenshot": lambda: "Screenshot",
        "open_folder": lambda: f"Open {a.get('folder')}",
        "system": lambda: f"{a.get('op', '').replace('_', ' ').capitalize()}",
        "task": lambda: f"Task: {plan.utterance}",
        "stop": lambda: "Bye",
    }.get(act, lambda: act)() + (f"  ·  in {a['in_app']}" if a.get("in_app") else "")


def run_in_app(goal: str, dry: bool = False, speaker: Speaker | None = None) -> str:
    """A task kept in one app (--app): straight to the screen loop, which acts only in that app. No route, no instant
    command: those could open another app or a website."""
    from spacedive import control, safety, trail

    control.new_task()
    lang.heard(goal)
    trail.record("heard", goal)
    if safety.paused():
        return safety.PAUSED_LINE
    if dry:
        from spacedive.act import run_mode

        with run_mode.forced("dry_run"):
            reply = "[dry] " + run_task(goal, speaker)
    else:
        reply = run_task(goal, speaker)
    trail.record("result", reply, action="task", ok=not _failed(reply))
    return reply


def run_text(args: argparse.Namespace) -> None:
    from spacedive.act import run_mode, task_scope

    if task_scope.app_scope():
        speaker = Speaker(enabled=not args.quiet)
        reply = run_in_app(args.text, args.dry_run or run_mode.dry(), speaker)
        deliver(speaker, args.text, reply, args.dry_run)
        return

    # Instant commands need no model and no key (spacedive/fast): "scroll down", "open Safari", "press cmd+t".
    quick = fast.on_final(args.text, dry=args.dry_run or run_mode.dry())
    if quick is not None:
        print(f"  ⚡ {quick}" if quick else "  ⚡ (game)")
        return
    brain = Brain()
    speaker = Speaker(enabled=not args.quiet)
    handle(brain, speaker, args.text, args.dry_run)


def run_goal(args: argparse.Namespace) -> None:
    """Multi-step closed-choice tool loop (not the AX Notes demo). Quiet."""
    from spacedive.act.tool_loop import run_tool_loop

    # Never butler-TTS on --goal. FEEDBACK=voice is ignored here.
    result = run_tool_loop(args.goal, quiet=True)
    print(f"  ◀ status={result['status']} steps={result['steps']} luna={result['luna_called']}")
    for row in result["trace"]:
        print(
            f"  trace: {row['tool']} → {row['observation'][:160].replace(chr(10), ' ')} → next={row.get('next')}"
        )


def run_feed_partials(args: argparse.Namespace) -> None:
    """Prove mid-sentence open: feed a phrase word-by-word through the partial policy and its complete gate."""
    from spacedive.voice.partials import PartialController

    phrase = args.feed_partials
    brain = Brain()
    speaker = Speaker(enabled=False)  # never speak during partial proof

    def exec_plan(plan: Plan) -> str:
        return execute(plan, dry=args.dry_run, speaker=speaker)

    ctrl = PartialController(brain, exec_plan, dry=args.dry_run)
    print(f"∿  Feeding partials ({args.word_ms}ms/word): {phrase!r}")
    history = ctrl.feed_words(phrase, word_ms=args.word_ms)
    ctrl.close()
    if not history:
        print("  ✗ no early action — mid-sentence not proven")
        sys.exit(2)
    first = history[0]
    print(f"  ✓ early actions: {[(h['action'], h.get('args', {}).get('app') or h.get('args', {}).get('title')) for h in history]}")
    if first["action"] != "open_app":
        print(f"  ⚠ first early action was {first['action']}, expected open_app for the viral Notes trick")
    try:
        front = actions.frontmost_app()
        print(f"  frontmost: {front}")
    except Exception:
        pass


class Session:
    """Shared runtime for all mic modes."""

    def __init__(self, args: argparse.Namespace) -> None:
        from spacedive.voice.audio import Listener
        from spacedive.voice.stt import WhisperServer

        if not actions.accessibility_ok():
            print("⚠ Accessibility permission missing: System Settings → Privacy & Security → Accessibility → add your terminal.")
        self.args = args
        self.brain = Brain()
        self.speaker = Speaker(enabled=not args.quiet)
        self.speaker.level_sink = _buddy_level()  # the buddy moves with the reply while it is spoken
        # Everyday F8 (--shortcut / default) uses Apple SFSpeech, not PortAudio.
        # Starting sounddevice then stopping it in run_option_space deadlocks on macOS
        # (FinishStoppingStream vs IOThread mutex) and never reaches the key tap.
        needs_portaudio = bool(
            args.ptt or args.always_on or args.hold or getattr(args, "smart", False)
        )
        self.stt: WhisperServer | None = None
        self.listener: Listener | None = None
        if needs_portaudio:
            self.stt = WhisperServer()
            self.stt.start()
            open_mic = bool(args.always_on or getattr(args, "smart", False))  # hands-free: never hear our own voice
            self.listener = Listener(device=args.device, gate=(lambda: bool(
                getattr(self, "speaker", None) is not None and self.speaker.speaking())) if open_mic else None)
            self.listener.on_level = _buddy_level()  # waveform follows the mic
            self.listener.start()

    def close(self) -> None:
        if self.listener is not None:
            self.listener.stop()
        if self.stt is not None:
            self.stt.stop()

    def process(self, pcm: np.ndarray) -> bool:
        """Transcribe + plan + execute. Returns False on 'stop'."""
        if len(pcm) < config.SAMPLE_RATE * 0.25:
            return True
        t0 = time.perf_counter()
        text = _transcribe(self.stt, pcm)
        stt_ms = int((time.perf_counter() - t0) * 1000)
        if not text:
            print("  (heard nothing)")
            return True
        if heard_own_voice(self.speaker, text):
            print(f"   ·  {text}   (ignored: our own reply)")
            return True
        print(f"🗣  {text}   ({len(pcm)/config.SAMPLE_RATE:.1f}s audio, stt {stt_ms}ms)")
        self.listener.pause(0.3)
        ok = handle(self.brain, self.speaker, text, self.args.dry_run)
        if self.speaker.speaking():
            self.listener.pause(0.9)
        self.listener.drain()
        return ok


# ------------------------------------------------------------------ wake word

WAKE_WORDS = [w.strip().lower() for w in os.environ.get("WAKE_WORDS", "alfred,jarvis,alfie,alford,elfred").split(",") if w.strip()]
FOLLOWUP_SECONDS = float(os.environ.get("FOLLOWUP_SECONDS", "8"))
_WAKE_RE = re.compile(r"^\W*(?:hey|hi|ok|okay|yo)?\W*(?P<w>" + "|".join(map(re.escape, WAKE_WORDS)) + r")\b\W*", re.I)
_WAKE_ANY = re.compile(r"\W*\b(?:" + "|".join(map(re.escape, WAKE_WORDS)) + r")\b\W*", re.I)


UNNAMED_COMMANDS = os.environ.get("UNNAMED_COMMANDS", "1") not in ("0", "false", "no")
UNNAMED_MIN_ADDRESSED = float(os.environ.get("UNNAMED_MIN_ADDRESSED", "0.7"))
UNNAMED_MIN_CONFIDENCE = float(os.environ.get("UNNAMED_MIN_CONFIDENCE", "0.7"))


def _fuzzy_wake(word: str) -> bool:
    import difflib

    w = word.lower().strip("',.!?;:")
    if len(w) < 4:
        return False
    for target in WAKE_WORDS:
        if w == target or difflib.SequenceMatcher(None, w, target).ratio() >= 0.75:
            return True
    return False


def strip_wake(text: str) -> tuple[bool, str]:
    """Return (addressed_to_us, command_text). The name may lead or appear anywhere,
    and whisper's misspellings of it (Alfrid, Halford, Alford's) count too."""
    m = _WAKE_RE.match(text)
    if m:
        return True, text[m.end():].strip()
    if _WAKE_ANY.search(text):
        return True, _WAKE_ANY.sub(" ", text, count=1).strip(" ,.")
    words = text.split()
    for i, w in enumerate(words):
        if _fuzzy_wake(w):
            rest = " ".join(words[:i] + words[i + 1:]).strip(" ,.")
            rest = re.sub(r"^(?:hey|hi|ok|okay|yo)\W+", "", rest, flags=re.I)
            return True, rest
    return False, text


# ------------------------------------------------------------------ modes

def run_smart(s: Session) -> None:
    """Hands-free. Mic is always open; only utterances that name the assistant (or follow
    a command within FOLLOWUP_SECONDS, or follow a Caps Lock tap) are sent to Spacedive."""
    from spacedive.voice.hotkey import CapsLockListener, capslock_remapped, remap_capslock

    armed = {"until": 0.0}

    def arm(seconds: float) -> None:
        armed["until"] = time.monotonic() + seconds

    def on_press() -> None:
        s.speaker.interrupt()
        ding(SOUND_START)
        arm(10.0)

    if not capslock_remapped():
        remap_capslock()
    tap = CapsLockListener(on_press, lambda: None)
    caps = tap.start()
    names = ", ".join(w.capitalize() for w in WAKE_WORDS[:2])
    print(f"🎙  Hands-free. Say \"{names.split(', ')[0]}, open chrome\"."
          + (" Or tap CAPS LOCK then speak." if caps else " (Caps Lock tap unavailable: no Accessibility/Input Monitoring.)")
          + f"  (Spacedive {s.brain.model}, whisper base.en, voice {s.speaker.engine}:{s.speaker.voice})")
    if FEEDBACK == "voice":
        s.speaker.say(flavor("Ready."), kind="chatter")
    else:
        ding(SOUND_DONE)
    s.listener.pause(0.8)
    s.listener.on_speech_start = lambda: OVERLAY.set("listening", "Listening…")
    while True:
        pcm = s.listener.next_utterance()
        OVERLAY.set("heard", "Transcribing…")
        t0 = time.perf_counter()
        text = _transcribe(s.stt, pcm)
        stt_ms = int((time.perf_counter() - t0) * 1000)
        if not text:
            OVERLAY.set("idle", IDLE_LABEL, revert_after=0.1)
            continue
        if heard_own_voice(s.speaker, text):
            print(f"   ·  {text}   (ignored: our own reply)")
            continue
        OVERLAY.set("heard", text)
        addressed, cmd = strip_wake(text)
        if not addressed and time.monotonic() < armed["until"]:
            addressed, cmd = True, text
        if not cmd and addressed:        # just the name: acknowledge and wait for the command
            ding(SOUND_START)
            arm(FOLLOWUP_SECONDS)
            continue
        gate = None
        if not addressed:
            if not UNNAMED_COMMANDS:
                print(f"   ·  {text}   (ignored: no name, stt {stt_ms}ms)")
                OVERLAY.set("idle", f"Ignored: {text}", revert_after=2.5)
                continue
            # No name: let Spacedive judge whether this is a command for the computer at all.
            gate = s.brain.evaluate(text)
            ok_cmd = (gate.args.get("addressed", 0) >= UNNAMED_MIN_ADDRESSED
                      and gate.confidence >= UNNAMED_MIN_CONFIDENCE)
            if ok_cmd and gate.action == "none":
                print(f"   ·  {text}   (Spacedive: none, addressed={gate.args.get('addressed')} conf={gate.confidence:.2f}, stt {stt_ms}ms)")
                continue
            if not ok_cmd:
                print(f"   ·  {text}   (ignored: addressed={gate.args.get('addressed')} {gate.action} conf={gate.confidence:.2f}, stt {stt_ms}ms)")
                OVERLAY.set("idle", f"Ignored: {text}", revert_after=2.5)
                continue
            cmd = text
        tag = f", addressed={gate.args.get('addressed')}" if gate else ""
        print(f"🗣  {cmd}   ({len(pcm)/config.SAMPLE_RATE:.1f}s audio, stt {stt_ms}ms{tag})")
        s.listener.pause(0.3)
        ok = handle(s.brain, s.speaker, cmd, s.args.dry_run, plan=gate)
        if s.speaker.speaking():
            s.listener.pause(0.9)
        s.listener.drain()
        arm(FOLLOWUP_SECONDS)
        if not ok:
            break


def run_capslock(s: Session) -> None:
    """Hold Caps Lock to talk, release to run. A short tap (<250 ms) toggles hands-free
    recording on; the next tap stops it."""
    from spacedive.voice.hotkey import CapsLockListener, capslock_remapped, remap_capslock

    if not capslock_remapped():
        remap_capslock()
        if not capslock_remapped():
            print("⚠ Could not remap Caps Lock with hidutil. Run scripts/setup.sh.")
    recording = threading.Event()
    done: queue.Queue[np.ndarray] = queue.Queue()
    state = {"pressed_at": 0.0, "latched": False}

    def collector() -> None:
        while True:
            recording.wait()
            s.listener.drain()
            parts: list[np.ndarray] = []
            while recording.is_set():
                try:
                    parts.append(s.listener.q.get(timeout=0.05))
                except queue.Empty:
                    pass
            done.put(np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32))

    threading.Thread(target=collector, daemon=True).start()

    def on_press() -> None:
        state["pressed_at"] = time.monotonic()
        if state["latched"]:          # tap while latched: stop
            state["latched"] = False
            recording.clear()
            ding(SOUND_STOP)
            return
        s.speaker.interrupt()
        ding(SOUND_START)
        recording.set()

    def on_release() -> None:
        held = time.monotonic() - state["pressed_at"]
        if not recording.is_set():
            return
        if held < 0.25:               # short tap: latch hands-free
            state["latched"] = True
            return
        recording.clear()
        ding(SOUND_STOP)

    tap = CapsLockListener(on_press, on_release)
    if not tap.start():
        from spacedive.voice.hotkey import open_permission_panes, request_permissions

        perms = request_permissions()
        print(f"✗ Global key tap refused. Permissions: {perms}")
        print("  Tick this app in System Settings → Privacy & Security → Accessibility AND Input Monitoring.")
        open_permission_panes()
        s.speaker.say("I need Accessibility and Input Monitoring permission. Please tick them in System Settings.", kind="ask")
        while True:
            time.sleep(2.0)
            tap = CapsLockListener(on_press, on_release)
            if tap.start():
                break
            if perms.get("accessibility") and perms.get("input_monitoring"):
                print("  Permissions granted but the tap still fails. Restart Spacedive.")
                s.speaker.say("Permissions granted. Please restart me.", kind="ask")
                sys.exit(3)
            perms = request_permissions()
    print(f"⌨️  Hold CAPS LOCK and speak. Tap it to toggle hands-free. (Spacedive {s.brain.model}, whisper base.en, voice {s.speaker.engine}:{s.speaker.voice})")
    s.speaker.say(flavor("Ready."), kind="chatter")
    while True:
        pcm = done.get()
        if not s.process(pcm):
            break


def _said_at_once(text: str) -> tuple[str, str] | None:
    """The talk-key path's own early answers. ("say", line) or ("copy", line): answered here ("" = nothing to say);
    ("goal", goal): a phrase rule turned the words into its goal; None: the words go on to the planner."""
    from spacedive import read_aloud, rules

    try:
        heard = rules.hear(text)
    except Exception as e:  # noqa: BLE001  (a broken rules file never stops a command)
        print(f"  ! rules: {e}", flush=True)
        heard = None
    if heard is not None:
        return ("goal", heard.goal) if heard.goal else ("say", heard.say)
    if read_aloud.wants_copy(text):  # "copy the answer": the last reply, in full, on the clipboard
        return "copy", read_aloud.copy_reply(_LAST_REPLY[0])
    said = read_aloud.handle(text)  # "read this aloud": the selected text, spoken as data, never run
    if said is not None:
        from spacedive.voice import talk

        talk.last_route = "answer"
        return "say", said
    return None


def run_option_space(s: Session) -> None:
    """Everyday mode: hold F8 (key 100) → live mic line in the pill → act. Idle does nothing.

    Global session CGEventTap so Finder (or any app) can be frontmost. Pill is hidden while
    idle. Appears only while listening. Click the visible pill to stop. No Caps Lock remap.
    Option / Option-Space / modifiers are never captured.
    """
    from spacedive.voice.hotkey import HOLD_LABEL, F8HoldListener, request_permissions
    from spacedive.voice.live_speech import AppleLiveSpeech
    from spacedive.voice.partials import PartialController

    from spacedive import broker

    # Approvals: the question appears in the pill; one press of the talk key = yes, timeout = no.
    approver = broker.KeyApprover(show=lambda text: OVERLAY.set("heard", text), hide=OVERLAY.hide,
                                  key_label="§" if "left of 1" in HOLD_LABEL else HOLD_LABEL,
                                  countdown=_countdown_pill())  # also a countdown pill by the companion
    broker.use(broker.Broker(approver, broker.default_audit_path(), policy=broker.default_policy()))

    # PortAudio is not started for this mode (see Session). Do not stop a stream here.
    session = {
        "holding": False,
        "armed_until": 0.0,
        "engine": None,
        "via_click": False,
    }
    lock = threading.Lock()
    from spacedive import control as _control

    # A Stop also drops a sentence released but not yet heard: it must not start a command after the stop.
    session["stops"] = session["heard_from"] = 0  # stops so far, and at the key down this sentence belongs to

    def _stopped() -> None:
        session["armed_until"] = 0.0
        session["stops"] = session.get("stops", 0) + 1

    _control.on_stop.append(_stopped)

    def armed() -> bool:
        return session["holding"] or time.monotonic() < session["armed_until"]

    def exec_plan(plan: Plan) -> str:
        if not armed():
            print(f"  · ignored ({HOLD_LABEL} not held)")
            return "ignored: shortcut idle"
        from spacedive import amend, control
        from spacedive.voice.partials import incomplete

        if amend.same_task(plan.utterance):  # a late fallback of the sentence that is already running (spacedive/amend)
            return "ignored: already running"
        if session["holding"] and incomplete(plan.utterance):  # "Open the" while still talking: the rest is coming
            print(f"  · waiting for the rest ({plan.utterance!r})", flush=True)
            return "waiting: unfinished"
        from spacedive.pointer import buddy

        reply = ""
        gen = control.begin_task(control.generation())  # § or Esc during it stops it (spacedive/control.py)
        buddy.get().begin(plan.utterance)  # working bar: "Opening Gmail", × stops, timer after 10 s
        buddy.get().send(cmd="stop_control", on=True)  # "Stop (§)" by the companion while it works
        try:
            reply = execute(plan, dry=s.args.dry_run, speaker=s.speaker, commanded=True)
            if not control.cancelled():  # stopped (or replaced by a newer command): its reply is not spoken
                deliver(s.speaker, plan.utterance, reply, s.args.dry_run)
            return reply
        except Exception as e:  # noqa: BLE001  (never a silent end: say it failed and why)
            from spacedive import applog
            from spacedive.act import synth

            if isinstance(e, synth.Stopped) or control.cancelled():
                reply = lang.t("Gestoppt.", "Stopped.")  # buddy.finish shows the quiet paused look
                return reply
            print("  ! " + applog.error("command", "command failed", e), flush=True)
            reply = failure_line(e) or lang.t("Das hat nicht geklappt.", "That didn't work.")
            deliver(s.speaker, plan.utterance, reply, s.args.dry_run)
            return reply
        finally:
            _pill_hide()  # the step pill ("3. Clicked Send") goes when the command is done
            control.end_task(gen)
            buddy.get().send(cmd="stop_control", on=False)
            buddy.get().finish(reply, failed=_failed(reply))  # check mark, short error, or just away
            buddy.get().state("idle")  # the buddy leaves when the command is done

    from spacedive import prep

    # Eager start: on a stable partial that is a screen task, route + observe + first decision (read-only).
    def early_instant(words: str) -> str | None:
        """Act while held, no model: a safe instant command (open an app or folder, scroll, switch tab, zoom)."""
        from spacedive.voice.partials import SAFE_INSTANT

        f = fast.get()
        if f.game:
            return None
        inst = f.commands.match(words)
        if inst is None or not SAFE_INSTANT(inst):
            return None
        said = f.commands.run(inst, dry=s.args.dry_run)
        OVERLAY.set("done", said or words, revert_after=1.5)  # the pill shows it at once, the key still held
        return said

    # Eager start: on a stable partial that is a screen task, route + observe + first decision (read-only).
    # Act while held: a stable partial asking for a safe instant action runs before the key goes up.
    ctrl = PartialController(s.brain, exec_plan, dry=s.args.dry_run, armed=armed,
                             prepare=None if s.args.dry_run else prep.start,
                             holding=lambda: bool(session["holding"]), instant=early_instant)

    def on_partial(text: str) -> None:
        if not session["holding"] and time.monotonic() >= session["armed_until"]:
            return
        mine = fast.on_partial(text, dry=s.args.dry_run)  # instant keys (spacedive/fast): game mode fires here
        OVERLAY.set("listening", text)
        print(f"  … {text}")
        if stream_on and not mine:  # each finished sentence runs on its own (spacedive/voice/stream.py)
            prompts.words(text)
            return
        if mine:
            if not fast.get().game:
                ctrl.note_partial(text)  # never the model; only the act-while-held timer watches it
            return  # a short key command: the model never sees it
        from spacedive import amend

        if amend.running() is not None:
            return  # a task is running: what is said now corrects it, at the final (spacedive/amend)
        ctrl.handle_transcript(text, final=False)

    def settle_question(text: str) -> bool:
        """Words said with the talk key down while an approval question waits. "Yes, go" is a yes, "no" is a no; both
        are used up (True). Anything else declines the step and goes on as the correction it is (False). No words
        heard: the question keeps waiting."""
        ask_at = session.pop("ask_words", None)
        if ask_at is None:
            return False
        from spacedive import amend
        from spacedive.voice import consent

        if not (text or "").strip():
            approver.listening = False
            return False
        yes = consent.says_yes(text)
        took = approver.answer_pending(yes, at=ask_at)
        approver.listening = False
        if yes:
            amend.drop_held()  # the task goes on: nothing to pick up again
            print(f"🗣  {text}  {'✓ approved' if took else '· the question was already over'}", flush=True)
            return True
        print(f"  ✗ declined: {text!r}", flush=True)
        if consent.says_no(text):
            return True
        give_up = time.monotonic() + 2.0  # the declined task ends first, else it would swallow the correction
        while took and amend.running() is not None and time.monotonic() < give_up:
            time.sleep(0.02)
        return False

    def on_final(text: str) -> None:
        if session.get("ask_words") is not None and settle_question("" if late_after_stop(session) else text):
            OVERLAY.hide()
            _buddy_idle()
            ctrl.reset_utterance()
            return
        if text and late_after_stop(session):
            # Stopped after this sentence began (Esc, Stop, the × or a tap): its words, even a late corrected
            # transcript, never start anything: no instant key, no answer, no task. Speak again for a new one.
            print(f"  · dropped after a stop: {text!r}", flush=True)
            OVERLAY.hide()
            _buddy_idle()
            ctrl.reset_utterance()
            return
        # Brief flash of heard text, then hide — never leave an idle "Hold F8" chip.
        if text:
            if armed():  # a slow model must not drop the command as "not held"; a Stop disarms it (armed_until 0)
                session["armed_until"] = max(session["armed_until"], time.monotonic() + 30.0)
            lang.heard(text)
            # -- done while the key was held (spacedive/voice/partials.py): never again; with more words, only the rest
            ran, rest = ctrl.early_match(text)
            if ran == "same":
                print(f"🗣  {text}  ⚡ already done while held", flush=True)
                ctrl.reset_utterance()
                _buddy_idle()
                return
            if ran == "rest":
                print(f"🗣  {text}  ⚡ first part done while held, now: {rest!r}", flush=True)
                ctrl.reset_utterance()
                text = rest
            # -- instant keys (spacedive/fast): short key command or game mode, < 1 ms, no model
            quick = fast.on_final(text, dry=s.args.dry_run)
            if quick is not None:
                print(f"🗣  {text}  ⚡ {quick}", flush=True)
                OVERLAY.set("done", quick or text, revert_after=0.8)
                ctrl.reset_utterance()
                return
            # -- end instant keys
            from spacedive import amend

            # -- answered at once, with or without a running task, never planned
            if amend.is_hearing_check(text):
                print(f"🗣  {text}  ✓ mic check", flush=True)
                session["carry"] = None
                deliver(s.speaker, text, lang.t("Ja, ich höre dich gut.", "Yes, loud and clear."), s.args.dry_run)
                _buddy_idle()
                ctrl.reset_utterance()
                return
            if amend.is_hush(text):
                print(f"🗣  {text}  🔇 hush", flush=True)
                _hush()
                OVERLAY.hide()
                _buddy_idle()
                ctrl.reset_utterance()
                return
            if amend.is_repeat(text) and amend.running() is None:
                again = _LAST_REPLY[0] or lang.t("Noch nichts zu wiederholen.", "Nothing to repeat yet.")
                print(f"🗣  {text}  ↺ {again}", flush=True)
                deliver(s.speaker, text, again, s.args.dry_run)
                _buddy_idle()
                ctrl.reset_utterance()
                return
            # -- said at once, never planned: rules ("whenever I open Slack, …", "yes", "pause rules"), the selection
            # read aloud, the last answer copied. A phrase rule's words become its goal and go on below.
            said = _said_at_once(text)
            if said is not None and said[0] == "goal":
                print(f"🗣  {text}  ⇢ rule: {said[1]}", flush=True)
                text = said[1]
            elif said is not None:
                print(f"🗣  {text}  ✓ {said[1][:80]}", flush=True)
                last = _LAST_REPLY[0]
                if said[1]:
                    deliver(s.speaker, text, said[1], s.args.dry_run)
                if said[0] == "copy":
                    _LAST_REPLY[0] = last  # "Copied." is not the answer: asking again copies the answer again
                OVERLAY.hide()
                _buddy_idle()
                ctrl.reset_utterance()
                return
            # -- "go on" after a takeover, "wait" or "my turn": the stopped task again, from the current screen
            again = amend.resume(text)
            if again:
                print(f"🗣  {text}  ▶ resume", flush=True)
                text = again
            # -- corrections while it works (spacedive/amend): passed into the running task, or "stop"
            taken = amend.intercept(text)
            if taken:
                print(f"🗣  {text}  ✎ {taken}", flush=True)
                OVERLAY.set("heard", text, revert_after=1.2)
                if taken in ("paused", "handed_back"):
                    OVERLAY.set("done", lang.t("Angehalten. Sag „weiter“.", "Paused. Say go on."), revert_after=1.5)
                    _buddy_idle()
                else:
                    show_correction(text, taken)  # the bar now shows the new instruction; the task goes on
                ctrl.reset_utterance()
                return
            if amend.is_stop(text):  # "stop", "abbrechen", "arrête" with nothing running: never a new task
                print(f"🗣  {text}  ■ stop", flush=True)
                from spacedive import control

                control.cancel_task()
                OVERLAY.set("done", lang.t("Gestoppt", "Stopped"), revert_after=0.8)
                _buddy_idle()
                ctrl.reset_utterance()
                return
            text = amend.followup(text) or text  # just finished: "send it to Mia" carries the previous goal
            # -- end corrections
            # -- the key is up, so the sentence is final: never dropped. "um" alone gets "Yes?"; a sentence that sounds
            # unfinished ("open the", "can you") still goes on: the router and the agent act on what is there or ask.
            from spacedive.voice.partials import join_carry, on_release

            text = join_carry(session.get("carry"), text, time.monotonic())
            session["carry"] = None
            back = on_release(text)
            if back is not None:
                print(f"🗣  {text}  · {back}", flush=True)
                deliver(s.speaker, text, back, s.args.dry_run)
                _buddy_idle()
                ctrl.reset_utterance()
                return
            OVERLAY.set("heard", text, revert_after=0.6)
            print(f"🗣  {text}", flush=True)
            if not s.args.dry_run:  # a question or a remark: its answer starts now, while the intent model runs
                from spacedive.modes import quick
                from spacedive.voice import talk

                if talk.is_question(text) and not quick.obvious_screen(text):
                    quick.start(text)
            before, acts = len(ctrl.history), ctrl.acts
            ctrl.handle_transcript(text, final=True)
            ctrl.wait_until_idle(timeout_s=8.0)
            give_up = time.monotonic() + 60.0
            while ctrl.deciding_final() and time.monotonic() < give_up and armed():
                time.sleep(0.05)  # a slow model: the final is still being planned, never plan it a second time
            # If mid-sentence already opened the app, the rest must still run on release.
            # `acts`: a key up meanwhile clears the history, and the command must not run twice.
            if len(ctrl.history) == before and ctrl.acts == acts and not ctrl.claimed() and armed():
                try:
                    plan = ctrl.plan_for(text) or s.brain.evaluate(text)
                    print(f"  → final-fallback {plan}", flush=True)
                    exec_plan(plan)  # exec_plan shows and speaks the reply once; never a second line
                except Exception as e:  # noqa: BLE001
                    from spacedive import applog

                    print("  ! " + applog.error("final-fallback", "command failed", e), flush=True)
                    line = failure_line(e) or lang.t("Ich erreiche das Modell gerade nicht.", "Couldn't reach the model.")
                    OVERLAY.set("error", line[:120], revert_after=3.0)
                    _buddy_idle()
                    deliver(s.speaker, text, line, s.args.dry_run)
            ctrl.reset_utterance()
        else:
            with lock:
                eng = session.get("engine") or session.get("last_engine")
            source = getattr(eng, "last_source", "")
            print(f"  · nothing to act on ({source or 'empty'})", flush=True)
            fast.on_final("", dry=s.args.dry_run)  # instant keys: close the utterance (game mode listens again)
            _buddy_idle()  # the spinner from key-up never stays
            if source == "none":  # speech, but no model answered and Apple had no words
                OVERLAY.set("error", lang.t("Nicht verstanden. Tippen: ⇧⌘Leertaste", "Couldn't make that out. Type: ⇧⌘Space"),
                            revert_after=2.5)
            elif source == "silence":
                OVERLAY.set("error", lang.t("Nichts gehört", "No speech heard"), revert_after=1.5)
            elif source == "mute":  # only zeros from the input: muted, unplugged or dead (spacedive/voice/mic_health.py)
                from spacedive.voice import mic_health

                OVERLAY.set("error", mic_health.line(), revert_after=4.0)
            else:
                OVERLAY.hide()
            ctrl.reset_utterance()

    def on_error(message: str) -> None:
        # Log only. Never open System Settings. Never re-trigger TCC dialogs.
        from spacedive import applog

        print("  ! " + applog.error("speech", message), flush=True)
        OVERLAY.set("error", message[:80], revert_after=2.5)

    # -- one continuous listen (spacedive/voice/stream.py): each finished sentence runs at once while listening goes on;
    # a tap (no hold) listens until you are done, a hold is push-to-talk. Later prompts wait for the running task,
    # corrections go into it (spacedive/amend.py). SPACEDIVE_PROMPT_STREAM=off: one sentence per press, as before.
    from spacedive.voice import stream as _stream

    def run_prompt(text: str, token: Any) -> None:
        stops, job = token if isinstance(token, tuple) else (session.get("stops", 0), None)
        if session.get("stops", 0) != stops:
            print(f"  · dropped after a stop: {text!r}", flush=True)
            return
        if job is not None:  # the clip model's words for this prompt's own audio; Apple's when it has none
            heard = job.result(3.0)
            if heard and heard.strip():
                text = heard.strip()
        session["heard_from"] = stops
        session["armed_until"] = max(session["armed_until"], time.monotonic() + 30.0)
        ctrl.reset_utterance()
        plan = scored.get(text)
        if plan is not None and not isinstance(plan, str):
            ctrl._plans[" ".join(text.split())] = plan  # the intent already asked while listening: no second call
        on_final(text)

    def cut_prompt(_text: str) -> Any:
        with lock:
            eng = session.get("engine")
        if eng is None or not hasattr(eng, "cut"):
            return False
        got = eng.cut()
        if got is None:
            return False  # key up meanwhile: the engine's own final carries these words
        ref = getattr(eng, "_stream_ref", None)
        if isinstance(ref, dict):
            ref["cuts"] = ref.get("cuts", 0) + 1
        job = None
        audio = got[1]
        if audio is not None and getattr(audio[0], "size", 0):
            from spacedive.voice import clip as _cliplib

            job = _cliplib._Job(lambda a, r: _cliplib.transcribe(a, r, timeout=4.0), audio[0], audio[1])
        return (session.get("stops", 0), job)

    def drop_echo() -> None:
        with lock:
            eng = session.get("engine")
        if eng is not None and hasattr(eng, "cut"):
            eng.cut()

    def tap_ended() -> None:
        """A tap listen went quiet: listening ends as if the key went up."""
        end_listen(cancel=False)

    def question_open() -> bool:
        """A question waits, and the talk key is (or was) down for it: a press since it opened, or a hold still going."""
        return bool(approver.pending and (session.get("ask_words") is not None
                                          or (session.get("holding") and not session.get("latched"))))

    def answer_words(text: str, token: Any) -> bool:
        began = prompts.began_at
        job = token[1] if isinstance(token, tuple) else None
        if job is not None:  # the better listener's words decide, the live ones only when it has none
            text = (job.result(3.0) or "").strip() or text
        if session.get("ask_words") is None:  # the question came up during this hold: only a clear answer counts,
            from spacedive.voice import consent  # and only when its first word came after the question

            yes = consent.says_yes(text)
            if not (yes or consent.says_no(text)) or not approver.answer_pending(yes, at=began):
                return False
            print(f"🗣  {text}  {'✓ approved' if yes else '✗ declined'}", flush=True)
            return True
        return settle_question(text)

    scored: dict[str, Any] = {}  # live text → the intent model's plan (its "complete" answer ends the sentence)

    def complete_score(text: str) -> float | None:
        """How finished the live words are. Grammar first (a trailing "and", "um", "the": not yet), then the intent
        model's own "complete" answer, asked once per text in the background (None until it answers)."""
        from spacedive.voice import consent
        from spacedive.voice.partials import judge

        if question_open() and (consent.says_yes(text) or consent.says_no(text)):
            return 0.95  # "yes", "okay", "go" are whole answers
        j = judge(text)
        if j != "complete":
            return -1.0 if j == "filler" else 0.0
        got = scored.get(text)
        if got is None:
            scored[text] = "asking"
            if len(scored) > 64:
                for k in list(scored)[:32]:
                    scored.pop(k, None)

            def ask() -> None:
                try:
                    scored[text] = s.brain.evaluate(text)
                except Exception:  # noqa: BLE001  (no model: the grammar said complete)
                    scored[text] = "failed"

            threading.Thread(target=ask, daemon=True, name="spacedive-complete").start()
            return None
        if got == "asking":
            return None
        if got == "failed":
            return 0.9
        try:
            return float(got.answers.get("complete", {}).get("noul", 0.9) or 0.0)
        except Exception:  # noqa: BLE001
            return 0.9

    prompts = _stream.PromptStream(run_prompt, complete=None if s.args.dry_run else complete_score, on_cut=cut_prompt, muted=lambda: bool(s.speaker.speaking()),
                                   on_discard=drop_echo, on_end=tap_ended, asked=question_open, answer=answer_words)
    _control.on_stop.append(prompts.clear)  # a stop drops the prompts still waiting
    stream_on = _stream.stream_on()

    def engine_final(text: str, eng_ref: dict) -> None:
        """The engine's last words (key up, or a tap listen ending). After prompts were cut, they are one more
        prompt in the queue; else the usual final."""
        if stream_on and eng_ref.get("cuts"):
            if text and text.strip():
                prompts.submit(text.strip(), (session.get("stops", 0), None))
            else:
                ctrl.reset_utterance()
                _buddy_idle()
                OVERLAY.hide()
            return
        on_final(text)

    def end_listen(*, cancel: bool) -> None:
        """A tap listen ends: a second tap (cancel: nothing was said, so nothing runs) or quiet."""
        with lock:
            if not session.get("latched"):
                return
            session["latched"] = False
            session["holding"] = False
            session["armed_until"] = time.monotonic() + 12.0
            eng = session["engine"]
            session["engine"] = None
            session["last_engine"] = eng
        prompts.stop(cancel=True)
        _pill_hide()
        _buddy_call("circle_end")
        ding(SOUND_STOP)
        if eng is None:
            return
        if cancel:
            print("  · tap: stopped listening", flush=True)
            eng.stop()
            OVERLAY.hide()
            _buddy_idle()
            ctrl.reset_utterance()
        else:
            eng.finish_hold()

    # Esc twice within SPACEDIVE_QUIT_WINDOW (0.6 s) stops everything; Control-Option-Esc twice quits (spacedive/control.py
    # StopKey). A quick double press of the talk key never quits: it was too easy to hit by accident.

    def on_press(*, via_click: bool = False, at: float | None = None) -> None:
        # `at`: when the key went down. A press from before an approval question opened never answers it.
        # A question is waiting: a tap says yes (on key up); a hold says no and what to do instead.
        if approver.pending and not via_click and (at is None or at >= getattr(approver, "_opened_at", 0.0)):
            session["ask_press"] = session["ask_words"] = at if at is not None else time.monotonic()
            approver.listening = True  # the answer is being said: the question does not run out
        elif approver.answer_pending(True, at=at):
            print(f"  ✓ approved ({HOLD_LABEL})", flush=True)
            ding(SOUND_START)
            return
        if session.get("latched") and session.get("engine") is None:
            session["latched"] = False  # the listen was taken over (a typed command): this press starts a new one
        if session.get("latched") and not session.get("ask_press"):  # tapped on before: this tap ends it
            end_listen(cancel=not prompts.end.text)  # words said before the second tap run, they are never dropped
            session["tap_off"] = True  # its key up is not a new release
            return
        from spacedive import amend, control, safety

        if safety.paused():  # pause everything: the talk key only shows the line
            if not safety.say(safety.PAUSED_LINE):
                OVERLAY.set("error", safety.PAUSED_LINE, revert_after=3.0)
            return
        stopped_at = 0.0
        asking = bool(session.get("ask_press"))
        amend.hold_running("press")  # a correction said in this hold goes on with the stopped (or declined) task
        if not asking and press_stops_task(control):  # § while a task runs: stop it; a tap ends there, a hold says the new command
            stopped_at = time.monotonic()
            ding(SOUND_STOP)
        _barge_in(s.speaker)  # talking over Spacedive: its reply stops at once
        if not asking:
            control.new_task()  # (a hold during a question keeps the task: it hears "no" and the correction)
        from spacedive.see import screen as _screen

        _screen.prime()  # capture + read the front window in the background, ready before the user stops speaking
        if not asking:
            from spacedive import prep as _prep

            _prep.read_ahead()  # the front window's controls are read while the user speaks (spacedive/prep.py)
        from spacedive.brain import warm

        warm.listen_started()  # open the model connections now, so the first decision skips the handshake
        with lock:
            if session["holding"]:
                return
            session["holding"] = True
            session["heard_from"] = session.get("stops", 0)  # a stop from now on drops what this hold says
            session["stopped_at"] = stopped_at
            session["via_click"] = via_click
            session["armed_until"] = time.monotonic() + 3600
            session["pressed_at"] = time.monotonic()
            ctrl.reset_utterance()
            fast.begin_utterance()  # instant keys: fresh de-dup; game mode lends the microphone to the key
            ding(SOUND_START)
            OVERLAY.set("listening", "…")
            _buddy_call("circle_start")  # circle something with the pointer while you talk
            eng_ref: dict = {"cuts": 0}
            level = _buddy_level()
            eng = AppleLiveSpeech(on_partial, (lambda t, r=eng_ref: engine_final(t, r)) if stream_on else on_final,
                                  on_error, hold_mode=True,
                                  on_level=_stream.level_hook(level, prompts) if stream_on else level,  # orb/waveform
                                  clip=_clip_recorder(),
                                  contextual_strings=_live_names())  # the whole hold → text at key up (spacedive/voice/clip.py)
            eng._stream_ref = eng_ref
            session["engine"] = eng
            if stream_on:
                prompts.start("hold")
        try:
            eng.start()
            print(f"  · listening (Apple live text {'on' if eng._apple else 'off'}, "
                  f"clip model {'on' if eng.clip is not None else 'off'})", flush=True)
        except PermissionError as e:
            on_error(str(e))
            with lock:
                session["holding"] = False
                session["via_click"] = False
                session["engine"] = None
                session["armed_until"] = 0.0
                session["ask_words"] = None
            approver.listening = False
            OVERLAY.hide()
        except Exception as e:  # noqa: BLE001
            on_error(str(e))
            with lock:
                session["holding"] = False
                session["via_click"] = False
                session["engine"] = None
                session["armed_until"] = 0.0
                session["ask_words"] = None
            approver.listening = False
            OVERLAY.hide()

    def on_release() -> None:
        with lock:
            if not session["holding"]:
                return
            ask_at = session.pop("ask_press", None)
            if ask_at is not None:
                # A short press with words in it is not a tap: a quick "no" must never count as a yes.
                tap = is_stop_tap(ask_at, time.monotonic()) and not prompts.end.text
                if tap:  # a tap is a yes; after a hold the words decide (settle_question)
                    session["ask_words"] = None
                    approver.listening = False
                    approver.answer_pending(True, at=ask_at)
                    print(f"  ✓ approved ({HOLD_LABEL})", flush=True)
                    session["holding"] = False
                    session["latched"] = False  # a tap listen ends with the answer too
                    session["via_click"] = False
                    session["armed_until"] = 0.0
                    eng = session["engine"]
                    session["engine"] = None
                    if eng is not None:
                        eng.stop()
                    OVERLAY.hide()
                    _buddy_call("circle_end")
                    return
            if is_stop_tap(session.pop("stopped_at", 0.0), time.monotonic()):
                session["holding"] = False  # a quick tap that stopped a task: just the stop, no new command
                session["via_click"] = False
                session["armed_until"] = 0.0
                eng = session["engine"]
                session["engine"] = None
                if eng is not None:
                    eng.stop()
                OVERLAY.hide()
                _buddy_call("circle_end")
                return
            if session.pop("tap_off", False):
                return
            eng = session["engine"]
            if (stream_on and _stream.tap_on() and not session.get("via_click") and eng is not None
                    and hasattr(eng, "cut") and _stream.is_tap(time.monotonic() - session.get("pressed_at", 0.0))):
                session["latched"] = True  # a tap: listening goes on until you are done (tap again to stop)
                eng.latched = True
                prompts.latch()
                OVERLAY.set("listening", lang.t("Ich höre zu …", "Listening…"))
                print("  · tap: listening until you are done (tap again to stop)", flush=True)
                return
            from spacedive.voice import turn_timing

            turn_timing.key_up()
            session["holding"] = False
            session["via_click"] = False
            session["released_at"] = time.monotonic()  # claps are not listened for right after the talk key
            # Arm long enough for the final transcript + PartialController decide
            # (brain.evaluate can take >3s when a wait-decide was already in flight).
            session["armed_until"] = time.monotonic() + 12.0
            eng = session["engine"]
            session["engine"] = None
            session["last_engine"] = eng  # its last_source says why a hold gave no words
            ding(SOUND_STOP)
        prompts.stop(cancel=True)  # the engine's final carries the words still open
        # Hide immediately so the browser is clear; on_final may briefly flash heard text.
        _pill_hide()
        _buddy_call("circle_end")  # a closed loop comes back as the region for this task
        try:  # "click this": the pointer position (and the element under it) as the talk key goes up
            from spacedive.pointer import here

            threading.Thread(target=here.remember, daemon=True, name="pointer-here").start()
        except Exception:  # noqa: BLE001
            pass
        if eng is not None and (getattr(eng, "_listening", False) or getattr(eng, "_parked", None) is not None):
            _buddy_busy()  # visible at once (<~10 ms): the spinner shows while the final transcript and the decision arrive
        if eng is not None:
            eng.finish_hold()

    def on_pill_click() -> None:
        """Click visible pill: stop if listening. (No idle pill — start is F8.)"""
        with lock:
            holding = session["holding"]
        if holding:
            on_release()

    OVERLAY.on_click = on_pill_click

    def on_panel_talk(ev: dict) -> None:
        """The panel's mic button: a click starts listening, the next click ends it (like holding the key)."""
        if ev.get("event") != "talk":
            return
        if ev.get("on"):
            threading.Thread(target=lambda: on_press(via_click=True), daemon=True, name="panel-talk").start()
        else:
            on_release()

    def on_typed(text: str) -> None:
        """Enter in the pill's text field (spacedive/typed): the same path as a spoken final transcript."""
        from spacedive import amend, control

        lang.heard(text)
        supersede_voice(session, lock)  # a voice final still on its way must not run as well
        if amend.running() is None:  # a new command (a running task takes it as a correction instead)
            _barge_in(s.speaker)
            control.new_task()
            try:
                from spacedive.see import screen as _screen

                _screen.prime()
            except Exception:  # noqa: BLE001  (vision is optional)
                pass
        with lock:
            session["armed_until"] = max(session["armed_until"], time.monotonic() + 12.0)
            session["heard_from"] = session.get("stops", 0)  # typed after any stop: it counts
            if not session["holding"]:
                ctrl.reset_utterance()
                fast.begin_utterance()
        print(f"⌨  {text}", flush=True)
        on_final(text)

    from spacedive import typed
    from spacedive.pointer import buddy as _buddy_mod

    _b = _buddy_mod.get()
    if _b.available:
        _b.handlers.append(typed.handler(on_typed))  # Enter in the pill's field or the panel; Esc there only closes it
        _b.handlers.append(on_panel_talk)

    from spacedive.voice import bargein

    if bargein.enabled() and s.speaker.enabled:
        bargein.watch(s.speaker.speaking, s.speaker.interrupt)
    tap = F8HoldListener(on_press, on_release)
    # Read-only check. Never prompt. Never open System Settings. Never retry-loop.
    perms = request_permissions()
    print(f"  · permissions probe: {perms}", flush=True)
    ok = tap.start()
    if not ok:
        print(f"✗ Global {HOLD_LABEL} tap refused. Permissions: {perms}. Not prompting.", flush=True)
        return

    from spacedive.voice.hotkey import combo_note, talk_label

    if combo_note():
        print(f"  ! {combo_note()}", flush=True)
    print(
        f"🎙  Hold {talk_label(tap.keys)} to talk (global tap — works with Finder frontmost). "
        f"Pill shows only while you hold; release (or click the pill) to finish. "
        f"Idle = no pill. Option not captured. (Spacedive {s.brain.model}, quiet={s.args.quiet})",
        flush=True,
    )
    OVERLAY.hide()
    rule_engine = _start_rules(s, session, on_typed)
    try:
        while True:
            time.sleep(0.5)
    finally:
        if rule_engine is not None:
            rule_engine.stop()
        OVERLAY.on_click = None
        ctrl.close()
        with lock:
            eng = session["engine"]
            session["engine"] = None
        if eng is not None:
            eng.stop()
        OVERLAY.hide()


def _start_rules(s: Session, session: dict, on_typed: Callable[[str], Any]) -> Any:
    """Rules in the running app (spacedive/rules.py): app and clap triggers run their goal as if it was typed, so the same
    checks and questions apply. Claps are not listened for while Spacedive speaks, while the talk key is held (and
    just after), or while everything is paused. Returns the engine, or None when it could not start."""
    from spacedive import rules, safety

    def run(goal: str, rule: Any) -> None:
        OVERLAY.set("heard", lang.t("Regel: {rule}", "Rule: {rule}", rule=rules.describe(rule)), revert_after=1.5)
        on_typed(goal)

    def quiet() -> str:
        now = time.monotonic()
        if s.speaker.speaking() or now - (getattr(s.speaker, "spoke_until", 0.0) or 0.0) < 0.8:
            return "speaking"
        if session.get("holding") or now - float(session.get("released_at", 0.0)) < 1.0:
            return "talk key"
        if safety.paused():
            return "paused"
        return ""

    from spacedive import control as _control

    try:
        return rules.start_in_app(run, busy=lambda: _control.task_active() or bool(session.get("holding")), quiet=quiet)
    except Exception as e:  # noqa: BLE001  (rules are extra: talking still works)
        from spacedive import applog

        print("  ! " + applog.error("rules", "rules could not start", e), flush=True)
        return None


def run_always_on(s: Session) -> None:
    """Dev flag: open mic. Prefer run_option_space (F8 hold) for everyday use."""
    from spacedive.voice.partials import PartialController

    print(f"🎙  Listening (Spacedive {s.brain.model}, whisper base.en, mid-sentence partials on). Say 'stop listening' to quit.")
    if not s.args.quiet:
        s.speaker.say(flavor("Ready."), kind="chatter")
    s.listener.pause(0.8)

    def exec_plan(plan: Plan) -> str:
        reply = execute(plan, dry=s.args.dry_run, speaker=s.speaker)
        deliver(s.speaker, plan.utterance, reply, s.args.dry_run)
        return reply

    ctrl = PartialController(s.brain, exec_plan, dry=s.args.dry_run)
    from spacedive.voice.audio import Stall
    from spacedive.voice.partials import join_carry, judge

    stall = Stall(2.0)  # words that stop changing end the sentence in a loud room
    carry: tuple[str, float] | None = None
    try:
        while True:
            stall.reset()
            pcm_final = s.listener.next_utterance_with_partials(
                on_partial=lambda pcm: _feed_rolling(s, ctrl, pcm, stall),
                partial_every_ms=450,
                stalled=stall,
            )
            text = _transcribe(s.stt, pcm_final) if len(pcm_final) >= config.SAMPLE_RATE * 0.25 else ""
            if text and heard_own_voice(s.speaker, text):
                print(f"   ·  {text}   (ignored: our own reply)")
                text = ""
            if text:
                text = join_carry(carry, text, time.monotonic())
                carry = None
                verdict = judge(text)
                if verdict != "complete":
                    print(f"   ·  {text}   ({verdict})")
                    if verdict == "incomplete":
                        carry = (text, time.monotonic())
                    text = ""
            if text:
                print(f"🗣  {text}   ({len(pcm_final)/config.SAMPLE_RATE:.1f}s audio)")
                ctrl.handle_transcript(text, final=True)
                time.sleep(0.5)
            if any(h.get("action") == "stop" for h in ctrl.history[-1:]):
                break
            ctrl.reset_utterance()
            s.listener.drain()
    finally:
        ctrl.close()


def _feed_rolling(s: Session, ctrl: Any, pcm: np.ndarray, stall: Any = None) -> None:
    if len(pcm) < config.SAMPLE_RATE * 0.4:
        return
    try:
        text = s.stt.transcribe(pcm)
    except Exception:
        return
    if stall is not None and text:
        stall.update(text)
    if text:
        print(f"  … partial: {text}")
        ctrl.handle_transcript(text, final=False)


def run_ptt(s: Session) -> None:
    print("⏎  Push-to-talk: Enter to start, Enter to stop.")
    while True:
        input("  [Enter] to talk… ")
        s.listener.drain()
        print("  recording, [Enter] to stop")
        parts: list[np.ndarray] = []
        stop = threading.Event()

        def _collect() -> None:
            while not stop.is_set():
                try:
                    parts.append(s.listener.q.get(timeout=0.1))
                except queue.Empty:
                    pass

        th = threading.Thread(target=_collect, daemon=True)
        th.start()
        input()
        stop.set(); th.join()
        if parts and not s.process(np.concatenate(parts)):
            break


def _buddy_level():
    """The buddy's level input (0..1, throttled to ~30 Hz), or None when there is no buddy."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        return b.level if b.available else None
    except Exception:  # noqa: BLE001  (feedback only)
        return None


def _buddy_call(name: str) -> None:
    """Feedback only: call a Buddy method (pause, circle_start, circle_end) when the buddy is there."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            getattr(b, name)()
    except Exception:  # noqa: BLE001
        pass


def _countdown_pill():
    """The buddy, for the broker's countdown pill; None without a buddy (the talk key still answers)."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        return b if b.available else None
    except Exception:  # noqa: BLE001
        return None


def _with_circle(goal: str) -> str:
    """The goal plus where you circled while talking (once, if fresh); else, when the sentence points ("click
    this", "close that", "here"), where the pointer was when the talk key went up (spacedive/pointer/here.py)."""
    note = ""
    try:
        from spacedive.pointer import buddy

        note = buddy.circle_note(buddy.get().circled())
    except Exception:  # noqa: BLE001
        pass
    if not note:
        try:
            from spacedive.pointer import here

            note = here.note(goal)
        except Exception:  # noqa: BLE001
            note = ""
    return f"{goal}\n({note})" if note else goal


def _buddy_feed(name: str, *args: Any) -> None:
    """The menu-bar panel's step list (spacedive/pointer/feed.py). Feedback only."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            getattr(b.feed, name)(*args)
    except Exception:  # noqa: BLE001
        pass


def supersede_voice(session: dict, lock: Any) -> bool:
    """A typed command replaces what the talk key heard but has not delivered yet: that engine is stopped, so its late
    final never runs too. Returns True when a pending voice final was dropped."""
    with lock:
        eng = session.get("engine") or session.get("last_engine")
        holding = session.get("holding")
        if holding:
            session["holding"] = False
            session["engine"] = None
    if eng is None or getattr(eng, "_delivered", False):
        return False
    try:
        eng.stop()
    except Exception:  # noqa: BLE001
        return False
    print("  · typed command replaces the voice one still on its way", flush=True)
    return True


STOP_TAP_S = 0.45  # a talk-key press shorter than this, made while a task ran, is only a stop


def late_after_stop(session: dict) -> bool:
    """A Stop came after the talk key went down for these words (or after they were typed): drop them."""
    return session.get("stops", 0) != session.get("heard_from", session.get("stops", 0))


def is_stop_tap(stopped_at: float, now: float) -> bool:
    """The press stopped a task and was let go quickly: a tap = stop only. Held longer = stop and say the new command."""
    return bool(stopped_at) and now - stopped_at < STOP_TAP_S


_SEARCH_PART = re.compile(r"^(?:please\s+)?(?:search|look up|find|such(?:e)?|suche nach)(?:\s+(?:for|nach))?\s+(.+)$", re.I)


def search_on(part: str, site: str) -> str | None:
    """'search for Spacedive' after 'go to LinkedIn': LinkedIn's own results page for Spacedive."""
    m = _SEARCH_PART.match(part.strip(" .,!?"))
    return actions.site_search_url(site, m.group(1)) if (m and site) else None


def inside_opened(plan: Plan, opened: bool) -> Plan:
    """After "go to LinkedIn", "search for Spacedive" means LinkedIn's own search, not a new app or a Google search:
    such a part goes to the screen loop, which works in the page that was just opened."""
    vague = (plan.action == "open_app" and plan.args.get("app") == "none") or plan.action in ("none", "web_search")
    if opened and vague and not re.search(r"\b(google|bing|duckduckgo)\b", plan.utterance, re.I):
        return Plan(plan.utterance, "task", max(plan.confidence, config.ACTION_MIN_CONFIDENCE), {"compound": False, "screen_only": True}, plan.answers, plan.latency_ms)
    return plan


def _version() -> str:
    try:
        from importlib.metadata import version

        for dist in ("spacedive", "jev"):
            try:
                return version(dist)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return "dev"


def press_stops_task(control: Any) -> bool:
    """The talk key went down while a command runs: stop that command (listening still starts; a quick tap ends it). True = stopped."""
    if not control.task_active():
        return False
    print("  ■ talk key: stop task", flush=True)
    control.cancel_task()
    control.new_task()  # the stopped command's generation is over: its loop stops even after CANCEL is cleared
    return True


def onboarding_page(onboarded: bool) -> str | None:
    """Which onboarding page to open at start: None = no window, "" = from the start, "permissions" = the switches.
    spacedive/setup.py sets SPACEDIVE_ONBOARDING_PAGE when a switch is off and the person was not shown it yet; after
    setup's own restart (Input Monitoring) the window comes back where it was."""
    from spacedive import setup

    page = os.environ.pop(setup.ONBOARDING_ENV, "") or setup.resume_page()
    if page:
        return page
    return None if onboarded else ""


def _start_panel() -> bool:
    """Start the buddy with the panel's state; True when the buddy draws the menu-bar item itself (cap "panel").
    First launch (no onboarded mark): the onboarding window opens there too."""
    try:
        from spacedive import settings
        from spacedive.pointer import buddy

        b = buddy.get()
        if not b.available or not b.panel_state():
            return False
        if not b.wait_hello(1.0):
            return False
        page = onboarding_page(settings.onboarded())
        if "onboarding" in b.caps and page is not None and os.environ.get("SPACEDIVE_ONBOARDING", "1") != "0":
            b.send(cmd="onboarding", **({"page": page} if page else {}))
        return "panel" in b.caps
    except Exception as e:  # noqa: BLE001
        print(f"  ! panel: {e}")
        return False


def _live_names() -> list[str]:
    """App names for the live words, so they are heard as names ("cmux", not "seat box")."""
    try:
        from spacedive.voice import clip

        return clip.names()
    except Exception:  # noqa: BLE001  (a hint only)
        return []


def _clip_recorder():  # noqa: ANN202
    """A recorder for this hold when a clip model can be asked (spacedive/voice/clip.py), else None (Apple's final)."""
    try:
        from spacedive.voice import clip

        if not clip.available():
            return None
        rec = clip.ClipRecorder()
        from spacedive.modes import quick

        rec.on_early = quick.early  # a question's answer starts while the key is still held (spacedive/modes/quick.py)
        return rec
    except Exception:  # noqa: BLE001
        return None


def _buddy_idle() -> None:
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            b.state("idle")
    except Exception:  # noqa: BLE001  (feedback only)
        pass


def _transcribe(stt, pcm) -> str:
    """One transcription for the listening loops: a failed request (network, key, model) prints why and counts as
    nothing heard, so the loop keeps listening instead of ending."""
    try:
        return stt.transcribe(pcm) or ""
    except Exception as e:  # noqa: BLE001
        from spacedive import applog

        print("  ! " + applog.error("speech", "transcription failed", e), flush=True)
        return ""


def _buddy_busy() -> None:
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            b.state("thinking")
    except Exception:  # noqa: BLE001  (feedback only)
        pass


def _mirror_to_buddy(overlay) -> None:
    """The buddy cursor shows the same state as the pill: waveform while listening, spinner while thinking."""
    from spacedive.pointer import buddy

    b = buddy.get()
    if not b.available:
        return
    buddy.mirror_overlay(overlay, b)  # one caption: the bubble while the buddy runs, the pill only without it
    b.state("idle")  # start the buddy next to the cursor


def show_correction(text: str, taken: str) -> None:
    """A spoken or typed correction reached the running task: the working bar shows the new instruction."""
    if taken != "amended":
        return
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            b.redirected(text)
    except Exception:  # noqa: BLE001
        pass


def _type_command() -> None:
    """Menu bar «Type a command…»: open the pill's text field."""
    from spacedive.pointer import buddy

    buddy.get().open_typing()


def stop_task() -> None:
    """Menu bar «Stop task» / Control-Option-Esc: the running agent stops after its current step."""
    from spacedive import control

    running = control.task_active()
    control.cancel_task()
    if running:  # the quiet paused look by the pointer, never a red error or the done burst; nothing when idle
        try:
            from spacedive.pointer import buddy

            b = buddy.get()
            if b.available:
                b.companion("paused", lang.t("Gestoppt", "Stopped"))
        except Exception:  # noqa: BLE001  (feedback only)
            pass


def _quit_from_keys() -> None:
    from spacedive import applog, control

    applog.info("app", "quit: Control-Option-Esc twice")
    try:
        OVERLAY.set("done", lang.t("Spacedive ist aus. Wieder öffnen: Programme › Spacedive",
                                   "Spacedive is off. Open it again from Applications."), revert_after=3.0)
    except Exception:  # noqa: BLE001
        pass
    control.quit_now()


_SPEAKER: list = [None]  # the session's speaker once it exists: Esc hushes it, every Stop silences it


def _speaking() -> bool:
    sp = _SPEAKER[0]
    return bool(sp is not None and sp.speaking())


def _hush() -> None:
    sp = _SPEAKER[0]
    if sp is not None:
        sp.interrupt()
    _caption("")  # the answer goes with its voice


def start_stop_controls() -> None:
    """Global keys: Esc stops a running task or hushes the voice; Esc twice within ~0.6 s (SPACEDIVE_QUIT_WINDOW)
    stops both and never quits; Control-Option-Esc once stops the task, twice quits. Needs the same permission as
    the talk key; Esc itself always reaches the app in front."""
    from spacedive import control

    if _hush not in control.on_stop:
        control.on_stop.append(_hush)  # every Stop (menu, keys, ×, the talk key, a takeover) also ends the speech
    key = control.StopKey(on_stop=stop_task, on_quit=_quit_from_keys,
                          on_esc=control.esc_stops(stop_task, speaking=_speaking, hush=_hush))
    if key.start():
        print(f"  · stop keys ready: Esc stops a running task or the voice, Esc twice (within {key.quit_window_s:g} s) "
              "stops everything; Control-Option-Esc stops the task, twice quits", flush=True)
    else:
        print("  · stop key unavailable (no Accessibility/Input Monitoring); use the menu bar", flush=True)




def run_voice(args: argparse.Namespace) -> None:
    global OVERLAY
    from spacedive import control, single
    from spacedive.voice.menubar import MenuBar, run_app

    control.install_exit_handlers()
    single.remember()  # `autodo stop` finds this process by its pid file
    from spacedive import applog

    applog.install_thread_hook()
    applog.info("app", f"start (pid {os.getpid()})")
    from spacedive import safety

    if safety.restore():  # paused before the restart: still paused
        print(f"  ■ {safety.PAUSED_LINE}", flush=True)
    real_overlay = None
    if not args.no_overlay and os.environ.get("OVERLAY", "1") not in ("0", "false", "no"):
        from spacedive.voice.overlay import Overlay
        OVERLAY = real_overlay = Overlay()
        _mirror_to_buddy(OVERLAY)

    def worker() -> None:
        start_stop_controls()
        s = Session(args)
        _SPEAKER[0] = s.speaker  # Esc and Stop silence this voice (start_stop_controls)
        try:
            from spacedive.voice import tts as _tts

            _tts.set_default(s.speaker)  # guide steps and suggestions speak on this voice too, so Esc hushes them
        except Exception:  # noqa: BLE001
            pass
        try:
            if args.ptt:
                run_ptt(s)
            elif args.always_on:
                run_always_on(s)
            elif args.hold:
                run_capslock(s)
            elif getattr(args, "smart", False):
                run_smart(s)
            else:
                # Everyday default: hold F8 (kVK_F8, key 100). Global tap.
                run_option_space(s)
        except KeyboardInterrupt:
            pass
        finally:
            s.close()

    # The menu-bar item is always there while listening, also with --quiet and --no-overlay. With a current buddy it
    # is the buddy's (the panel: ask, mode, live steps, recent tasks); else this plain menu.
    on_jobs = None
    panel = _start_panel()
    run_app(worker, MenuBar(on_stop=stop_task, on_quit=control.quit_now, on_jobs=on_jobs,
                            on_type=_type_command, show_item=not panel), overlay=real_overlay)
    control.kill_helpers()


def key_problem(exc: BaseException, check=None) -> str | None:
    """A command failed because of the OpenRouter key (none, refused, out of credits): one plain line with the next
    step, from the same check `spacedive key` runs. None for anything else (a real bug keeps its traceback)."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code not in (401, 402, 403):
            return None
    elif isinstance(exc, SystemExit):
        if not (isinstance(exc.code, str) and "API_KEY is not set" in exc.code):
            return None
    elif not (isinstance(exc, RuntimeError) and "API_KEY is not set" in str(exc)):
        return None
    from spacedive import apikey

    if check is None:
        def check():
            with httpx.Client(timeout=5.0) as c:
                return apikey.current(client=c)[0]
    try:
        st = check()
    except Exception:  # noqa: BLE001 - the check itself failed: still say what to do
        return f"OpenRouter key: it is missing or was refused. {apikey.FIX_NEW_KEY}"
    if st.ok:  # the key works: this was something else (a model or account setting); keep the real error
        return None
    return f"OpenRouter key: {st.line()}"


def main() -> None:
    try:
        return _main()
    except (Exception, SystemExit) as e:  # noqa: BLE001
        msg = key_problem(e)
        if msg is None:
            raise
        print(msg, file=sys.stderr)
        return 1


def _main() -> None:
    if sys.argv[1:2] in (["status"], ["try"], ["key"], ["login"]):  # easy start and checks (spacedive/easyrun.py)
        from spacedive import easyrun

        return easyrun.main(sys.argv[1:])
    if sys.argv[1:2] in (["stop"], ["status"]):
        from spacedive import control

        return control.main(sys.argv[1:])
    if sys.argv[1:2] == ["audit"]:  # spacedive audit [verify]: the approval log and its hash chain (spacedive/audit.py)
        from spacedive import cli

        return cli.main(sys.argv[1:])
    if sys.argv[1:2] == ["log"]:  # spacedive log [-n 40] [--no-follow] [--errors] [--path]: the app log
        from spacedive import applog

        return applog.main(sys.argv[2:])
    if sys.argv[1:2] == ["report"]:  # spacedive report: the last steps + version as a zip in ~/Downloads (spacedive/trail.py)
        from spacedive import trail as trail_mod

        return trail_mod.main(sys.argv[2:])
    if sys.argv[1:2] == ["mcp"]:  # spacedive mcp: a stdio MCP server for other agents (spacedive/mcp_server.py)
        from spacedive import mcp_server

        return mcp_server.main(sys.argv[2:])
    if sys.argv[1:2] == ["demo"]:  # spacedive demo ["goal"]: scripted dry run, no key, no network (spacedive/demo.py)
        from spacedive import demo

        return demo.main(sys.argv[2:])
    if sys.argv[1:2] == ["onboarding"]:  # spacedive onboarding: the first-launch window again (spacedive/settings.py)
        from spacedive import settings

        return settings.main(["onboarding"])
    if sys.argv[1:2] == ["rules"]:  # spacedive rules [list|delete|pause|resume|claps]: spoken rules (spacedive/rules.py)
        from spacedive import rules

        return rules.main(sys.argv[2:])
    if sys.argv[1:2] == ["doctor"]:
        from spacedive import doctor

        return doctor.main(sys.argv[2:])
    if sys.argv[1:2] == ["voice"]:  # spacedive voice [use|install|remove|test]: how Spacedive talks back
        from spacedive.voice import manage

        return manage.main(sys.argv[2:])
    if sys.argv[1:2] == ["uninstall"]:
        from spacedive import uninstall

        return uninstall.main(sys.argv[2:])
    if sys.argv[1:2] == ["live"] or (os.environ.get("SPACEDIVE_MODE", "").lower() == "live" and len(sys.argv) == 1):
        from spacedive.live import run as live  # one realtime model: mic + front window in, speech + actions out

        return live.main(sys.argv[2:])
    if sys.argv[1:2] in (["ask"], ["apps"], ["settings"]):
        from spacedive import cli

        return cli.main(sys.argv[1:])
    p = argparse.ArgumentParser(prog="spacedive", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"Spacedive {_version()}")
    p.add_argument("--text", help="run one command from text instead of the microphone")
    p.add_argument(
        "--goal",
        help="run the closed-choice tool loop (web_search, spreadsheet, Luna prose, …); max 8 steps",
    )
    p.add_argument(
        "--feed-partials",
        metavar="PHRASE",
        help="prove mid-sentence open: feed PHRASE word-by-word (no mic). Example: "
             "'open the notes app and create a note that says meeting notes'",
    )
    p.add_argument("--word-ms", type=int, default=280, help="ms between fed partial words (with --feed-partials)")
    p.add_argument("command", nargs="?", help='one command to run, like --text: spacedive --dry-run "open Safari"')
    p.add_argument("--dry-run", action="store_true",
                   help="plan on the real screen and show the pointer at the target; post nothing (= --mode dry_run)")
    p.add_argument("--mode", choices=("drive", "background", "dry_run"),
                   help="drive: real mouse; background: pointer stays put; dry_run: shows, posts nothing (default: Settings)")
    p.add_argument("--shortcut", action="store_true", help="hold F8 (key 100) to talk (default everyday mode)")
    p.add_argument("--smart", action="store_true", help="hands-free wake-word mode (dev)")
    p.add_argument("--hold", action="store_true", help="Caps Lock hold-to-talk (requires hidutil remap; not used by default)")
    p.add_argument("--always-on", action="store_true", help="open mic, every utterance is a command (dev flag)")
    p.add_argument("--ptt", action="store_true", help="push-to-talk in the terminal (Enter to start/stop)")
    p.add_argument("--device", help="input device index or name substring (see `uv run python -m sounddevice`)")
    p.add_argument("--quiet", action="store_true", help="no spoken replies")
    p.add_argument("--no-overlay", action="store_true", help="no floating transcription pill")
    p.add_argument("--max-steps", type=int, metavar="N",
                   help="a screen task stops after N actions (default 40; = SPACEDIVE_MAX_STEPS)")
    p.add_argument("--max-seconds", type=float, metavar="N",
                   help="a screen task starts no step after N seconds (0 = no limit; default 900; = SPACEDIVE_MAX_SECONDS)")
    p.add_argument("--app", metavar="NAME",
                   help='keep the task in one app: every step acts in NAME, other apps are refused ("Notes")')
    p.add_argument("--local", action="store_true",
                   help="local only: models run on this Mac (Ollama), every other request is refused (= SPACEDIVE_LOCAL=1)")
    args = p.parse_args()
    if args.max_steps is not None:
        from spacedive.act.agent import MAX_STEPS_CEILING

        if not 1 <= args.max_steps <= MAX_STEPS_CEILING:
            p.error(f"--max-steps takes a number from 1 to {MAX_STEPS_CEILING}")
        os.environ["SPACEDIVE_MAX_STEPS"] = str(args.max_steps)  # this process and the helpers it starts
    if args.max_seconds is not None:
        from spacedive.act import task_scope

        bad = task_scope.check_seconds(args.max_seconds)
        if bad:
            p.error(bad)
        os.environ["SPACEDIVE_MAX_SECONDS"] = f"{args.max_seconds:g}"
    if args.app is not None:
        if not args.app.strip():
            p.error("--app needs an app name")
        os.environ["SPACEDIVE_TASK_APP"] = " ".join(args.app.split())
    if args.command and not args.text:
        args.text = args.command
    if args.mode:
        os.environ["SPACEDIVE_RUN_MODE"] = args.mode  # this process and the helpers it starts
    args.dry_run = args.dry_run or args.mode == "dry_run"
    if args.local:
        from spacedive import local

        local.from_argv(["--local"])
        local.activate()
    if args.device and args.device.isdigit():
        args.device = int(args.device)
    if args.feed_partials:
        run_feed_partials(args)
    elif args.text:
        run_text(args)
    elif args.goal:
        run_goal(args)
    else:
        if not (args.ptt or args.always_on or args.smart or args.hold) and not _speech_usage_declared():
            print("Voice needs Spacedive.app: macOS gives the microphone to that app, not to this terminal.\n"
                  "Start it with: spacedive   (check what is missing: spacedive doctor)", file=sys.stderr)
            return 2
        run_voice(args)


def _speech_usage_declared() -> bool:
    """True inside an app whose Info.plist explains speech use. Plain Python without it is killed by macOS on first use."""
    if os.environ.get("SPACEDIVE_SPEECH_GUARD", "1") == "0":
        return True
    try:
        from Foundation import NSBundle  # type: ignore

        return NSBundle.mainBundle().objectForInfoDictionaryKey_("NSSpeechRecognitionUsageDescription") is not None
    except Exception:
        return True


if __name__ == "__main__":
    sys.exit(main())
