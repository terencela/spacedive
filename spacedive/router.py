"""One Spacedive for everything: decide per spoken command where it runs.

`handle()` returns the sentence to say, or None for "desktop" (the caller runs the click/type loop).
"""
# desktop  click/type in the Mac app in front (default)      browser  websites through agent-browser
# script   the app's AppleScript dictionary (exact)           shortcut a saved Shortcut by name
# draw     BimCraft building model                           ask/document  answers about the screen or the file in front
# reach    read the web (YouTube subtitles, Reddit …), only with SPACEDIVE_REACH=1
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from spacedive import packs
from spacedive.brain import llm

SYSTEM = """You route one spoken command (in any language) to the best of these routes:
{menu}
Rules: pick the route whose tool does the job most directly. Only use "ignore" when it is clearly not a command. "desktop" is the fallback for anything on the Mac screen
that no other route covers. A request about websites, searching the web or filling web forms is "browser". Drawing or
changing a building model (walls, doors, windows, floors, rooms, levels) is "draw".
Changing the workbook that is open in Excel on screen is "script" if Excel is listed there.
"ask" and "document" only answer; they never write, type, click or change anything. Making a list, a note or a draft from
what is on the screen ("make a shopping list from this recipe", "draft a reply") is "desktop". A question about a web page
or anything else on screen that is not a document file is "ask".
Exact beats clicking: when the command is about an app listed under "script" (named, or the app in front), pick "script"
(Apple Notes/Reminders/Calendar stay "apple"). When it names one of the saved shortcuts, pick "shortcut".
"desktop" stays the fallback for everything else.
{front}Commands about something shown in the app in front (a button, list, item, card, menu, slider, field, picture or text
on the page or in the window) are "desktop", also when a browser is in front: "browser" is for going to another website or
searching the web, "apple" only when Notes, Reminders or Calendar is named or in front, "script" for a browser only for its
tabs, windows and addresses, never for what is on the page. A question that only asks where something is, how to do
something or what something does ("where is the share button?", "wo ist der Teilen-Knopf?") is "ask", never "desktop".
Answer JSON only: {{"route": "<one of: {names}>", "lang": "<ISO 639-1 code of the command's language>"}}"""


def front_context() -> str:
    """'The app in front is Safari, window "Gym".' (empty when it cannot be read)."""
    try:
        from spacedive.act import actions

        app = actions.frontmost_app()
    except Exception:  # noqa: BLE001
        return ""
    if not app:
        return ""
    title = ""
    try:
        import ApplicationServices as AS  # type: ignore

        el = AS.AXUIElementCreateApplication(actions.frontmost_pid())
        err, win = AS.AXUIElementCopyAttributeValue(el, "AXFocusedWindow", None)
        if err == 0 and win is not None:
            err, t = AS.AXUIElementCopyAttributeValue(win, "AXTitle", None)
            title = str(t or "") if err == 0 else ""
    except Exception:  # noqa: BLE001
        pass
    return f'The app in front is {app}' + (f', window "{title[:80]}"' if title else "") + "."


def available_routes() -> dict[str, str]:
    out = {"desktop": "Click and type in the Mac app that is in front: any native app, menus, settings, forms.",
           "ask": "A question about what is on the screen or how to do something in the app in front: explain and point, do not act.",
           "document": "A question about the document or file open in front (PDF, Word, text): summarise it, find something in it, explain it.",
           "apple": "Apple Notes, Reminders or Calendar: make a note, a reminder, a calendar event, or read them.",
           "ignore": "Not a command for the computer: chatter, thinking aloud, a remark, a question that needs no action."}
    from spacedive import local

    if local.web_allowed() and _agent_browser_installed():
        out["browser"] = "Work on websites: open pages, search, read, click, fill forms."
    try:
        from spacedive.routes import bimcraft

        if (bimcraft.bimcraft_dir() / "devshell" / "serve.mjs").exists():
            out["draw"] = "Draw or change a building model in BimCraft: walls, doors, windows, floors, levels, grids."
    except Exception:  # noqa: BLE001
        pass
    out.update(app_routes())
    from spacedive.routes import reach

    if reach.enabled():
        out["reach"] = "Read the web: YouTube/Bilibili subtitles, Reddit, X, GitHub, any URL (read only)."
    return out


ROUTER = os.environ.get("AUTODO_ROUTER", "llm")  # llm: fast text model (JSON) | jev: one Spacedive choice (~0.2 s)


def decide_jev(utterance: str, available: dict[str, str], post=None) -> str:
    """The same routing as a typed Spacedive choice: no generated text, ~0.2 s. AUTODO_ROUTER=jev."""
    from spacedive import config
    from spacedive.brain.policy import post_json, validate_choice

    body = {
        "model": os.environ.get("TYPESAFE_MODEL", config.SPACEDIVE_MODEL),
        "state": {"utterance": utterance, **({"front": front_context()} if post is None else {})},
        "questions": {"route": {"type": "choice", "criteria": dict(available), "instructions": (
            "`utterance` is one spoken command (in any language) to a Mac assistant. Which route does the job most directly? "
            "desktop is the fallback for anything on the Mac screen no other route covers. Websites, web search and web forms are "
            "browser. Drawing or changing a building model is draw. ignore only when it is clearly not a command.")}},
    }
    ans = (post or post_json)(config.TYPESAFE_URL, os.environ.get("TYPESAFE_API_KEY") or config.TYPESAFE_API_KEY, body)
    return validate_choice(ans["answers"]["route"], available)["choice"]


def app_routes(apps: list | None = None, front: str | None = None, shortcut_names: list[str] | None = None) -> dict[str, str]:
    """The app coverage layers as routes: `script` (AppleScript dictionaries), `shortcut` (saved Shortcuts) and more.
    Only offered when something on this Mac can use them."""
    out: dict[str, str] = {}
    try:
        from spacedive import coverage
        from spacedive.routes import script, shortcuts

        apps = coverage.installed() if apps is None else apps
        front = script.front_app_name() if front is None else front
        names = [a.name for a in apps if a.scriptable and a.name not in ("Notes", "Reminders", "Calendar")]
        if names:
            here = f" The app in front now is {front}." if front else ""
            out["script"] = ("Do it exactly through the app's own scripting (AppleScript), no clicking, for these apps: "
                             + ", ".join(names[:40]) + f".{here} Prefer this over desktop for them: play/pause/next song, "
                             "read or change documents, windows, files in Finder, mail, browser tabs, cells, slides.")
        sc = shortcuts.list_shortcuts() if shortcut_names is None else shortcut_names
        if sc:
            out["shortcut"] = "Run one of your saved shortcuts by its name: " + ", ".join(sc[:40]) + "."
    except Exception as e:  # noqa: BLE001
        print(f"  ! app routes: {e}")
    return out




FLY_ROUTES = ("script", "shortcut", "apple", "document")


def fly_to_front(route: str) -> None:
    """A route acts without a click target: the buddy still shows where, over the front window (never raises)."""
    try:
        from spacedive import lang
        from spacedive.pointer import buddy
        from spacedive.see import screen

        b = buddy.get()
        if not getattr(b, "available", False):
            return
        win = screen.front_window()
        if win is not None:
            r = win["bounds"]
            b.fly_before_act({"rect": {"x": r["x"], "y": r["y"], "w": r["w"], "h": min(r["h"], 120.0)}, "label": win["app"] or route},
                             lang.t("Erledige", "Working in"))
    except Exception as e:  # noqa: BLE001
        print(f"  · buddy: {e}", flush=True)


def _agent_browser_installed() -> bool:
    return bool(shutil.which("agent-browser") or (Path.home() / ".local/bin/agent-browser").exists())



def decide(utterance: str, available: dict[str, str], chat=llm.chat_json) -> str:
    if len(available) <= 1:
        return "desktop"
    if ROUTER == "jev" and chat is llm.chat_json:
        try:
            return decide_jev(utterance, available)
        except Exception as e:  # noqa: BLE001  (fall back to the text model)
            print(f"  ! jev router: {e}")
    menu = "\n".join(f"- {k}: {v}" for k, v in available.items())
    front = front_context() if chat is llm.chat_json else ""
    try:
        ans = chat(SYSTEM.format(menu=menu, names=", ".join(available), front=front + "\n" if front else ""), utterance,
                   max_tokens=400)
    except Exception as e:  # noqa: BLE001  (no network, bad answer: the click loop is the safe default)
        print(f"  ! router: {e}")
        return "desktop"
    r = str(ans.get("route", "desktop"))
    if ans.get("lang"):  # the reply language when the words alone gave no clear signal (spacedive.lang.hint)
        from spacedive import lang

        lang.hint(str(ans["lang"]))
    return r if r in available else "desktop"




def handle(utterance: str, *, available: dict[str, str] | None = None, chat=llm.chat_json) -> str | None:
    from spacedive import lang

    lang.heard(utterance)  # replies follow the language of what was just said
    from spacedive.modes import guide

    if available is None and guide.wants(utterance):  # "how do I …", "show me where …", "zeig mir …": teach, never act
        from spacedive.voice import talk

        print("  ⇢ route: guide (phrase)")
        talk.last_route = "guide"
        return guide.handle(utterance)
    # --- drag and drop (spacedive/act/drag.py): a calendar date move runs exactly as AppleScript; "drag X to Y" and a date
    # move whose event the script did not find (or is recurring) go straight to the click loop, which drags. ---
    if chat is llm.chat_json:  # the live path (tests pass their own chat and never reach osascript)
        from spacedive.act import drag as _drag

        req = _drag.parse(utterance)
        if req is not None:
            from spacedive.routes import calendar_move

            said = calendar_move.handle(utterance)
            if said is not None:
                return said
            if req.explicit or req.when is not None or req.position:
                print("  ⇢ route: desktop (drag)")
                return None
    # --- end drag and drop ---
    from spacedive.brain import guard

    bound = guard.screen_bound(utterance)
    if bound is not None:  # "type X in the search box", "… with command K": the app in front, never another route
        print(f"  ⇢ route: desktop ({'named shortcut' if bound == 'keys' else 'field on screen'})")
        from spacedive.voice import talk

        talk.last_route = "desktop"
        return None
    if available is None and chat is llm.chat_json:
        from spacedive.routes import docs

        said = docs.counted(utterance, text=lambda: "")  # "how many words …" with Word in front: Word's own count
        if said is not None:
            print("  ⇢ route: document (Word's own count)")
            return said
    av = available if available is not None else available_routes()
    from spacedive import prep

    route = prep.route_for(utterance) if chat is llm.chat_json else None  # decided while the user was still speaking
    if route is not None and route in av:
        print(f"  ⇢ route: {route} (prepared)")
    else:
        route = decide(utterance, av, chat)
        print(f"  ⇢ route: {route}")
    from spacedive.voice import talk

    talk.last_route = route
    pack = packs.active() if os.environ.get("SPACEDIVE_PACK") else None
    context = pack.context(utterance) if pack else ""
    if route == "ignore":
        return ""
    if route == "desktop":
        if guide.always() and chat is llm.chat_json:  # Settings → Show me how → Always: teach the screen task
            talk.last_route = "guide"
            return guide.handle(utterance)
        return None
    if route in FLY_ROUTES and chat is llm.chat_json:
        fly_to_front(route)  # routes act without a click target: the buddy still shows where
    if route == "ask":
        from spacedive.modes import explain

        return explain.handle(utterance)
    if route == "document":
        from spacedive.routes import docs

        if docs.front_document() is None:  # a web page or an app window, no file: answer from the screen
            print("  ⇢ document: no document file in front, asking the screen")
            from spacedive.modes import explain

            return explain.handle(utterance)
        return docs.handle(utterance)
    if route == "apple":
        from spacedive.routes import apple

        return apple.handle(utterance)
    if route == "script":
        from spacedive.routes import script

        return script.handle(utterance)  # None → the click loop
    if route == "shortcut":
        from spacedive.routes import shortcuts

        return shortcuts.handle(utterance)
    if route == "browser":
        from spacedive.modes import web_agent

        return web_agent.run(utterance, context=context)
    if route == "draw":
        from spacedive.modes import draw

        return draw.handle(utterance)
    if route == "reach":
        from spacedive.routes import reach

        return _reach(utterance, reach)
    return None  # an unknown route: the click loop


def _reach(utterance: str, reach: Any) -> str:
    import re

    from spacedive import lang

    m = re.search(r"https?://\S+", utterance)
    if not m:
        return lang.t("Ich brauche einen Link zum Lesen.", "I need a link to read.")
    text = reach.read(m.group(0))
    from spacedive.brain.luna import route_generation

    return route_generation(f"Summarise in two short sentences, in {lang.say_in()}:\n{text[:6000]}", max_tokens=200)


