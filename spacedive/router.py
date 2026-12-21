"""One Spacedive for everything: decide per spoken command where it runs.

`handle()` returns the sentence to say, or None for "desktop" (the caller runs the click/type loop).
"""
# desktop  click/type in the Mac app in front (default)      browser  websites through agent-browser
# script   the app's AppleScript dictionary (exact)           shortcut a saved Shortcut by name
# draw     BimCraft building model                           ask/document  answers about the screen or the file in front
# reach    read the web (YouTube subtitles, Reddit …), only with SPACEDIVE_REACH=1
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

from spacedive import packs
from spacedive.brain import llm

SYSTEM = """You route what the user just said to Spacedive, the assistant on their Mac. They hold the talk key while they
speak, so every word is meant for you, and almost everything they say is something to do. The routes:
{menu}
How to choose:
- The default is doing. Any wording that can be read as a wish to act is a route that acts: an order, a polite question
  ("can you …", "could you please …", "kannst du …"), a wish ("I want this shorter"), slang, swearing, fillers, a half
  sentence, a vague or creative ask ("make this nicer", "make a star", "draw a circle", "fix this"). Reactions on a page
  (like, unlike, love, star, follow, pin, upvote) are actions on what is on the screen, not comparisons. A misheard word
  ("unlock the first post" on a feed) means the action that fits the screen.
- "answer", "ask" and "document" only for a clear question that wants to know something and changes nothing ("what is on
  my screen?", "how much is 18% of 2340?", "what does this error mean?"). If doing it would serve the request better,
  do it: "can you open Safari?" acts.
- When unsure between answering and doing, do it: pick the acting route, "desktop" when nothing else fits. The screen
  agent then looks at the screen and works out what is meant.
- "cancel" only when the user calls off what they just said ("never mind", "forget it", "vergiss es").
Pick the route whose tool does the job most directly. "desktop" is the fallback for anything on the Mac screen that no
other route covers. A request about websites, searching the web or filling web forms is "browser". Drawing or changing a
building model (walls, doors, windows, floors, rooms, levels) is "draw".
Changing the workbook that is open in Excel on screen is "script" if Excel is listed there.
"ask" and "document" only answer; they never write, type, click or change anything. Making a list, a note or a draft from
what is on the screen ("make a shopping list from this recipe", "draft a reply") is "desktop". A question about a web page
or anything else on screen that is not a document file is "ask".
Exact beats clicking: when the command is about an app listed under "script" (named, or the app in front), pick "script"
(Apple Notes/Reminders/Calendar stay "apple"). When it names one of the saved shortcuts, pick "shortcut".
"desktop" stays the fallback for everything else.
{front}Commands about something shown in the app in front (a button, list, item, post, card, menu, slider, field, picture or
text on the page or in the window) are "desktop", also when a browser is in front: "browser" is for going to another
website or searching the web, "apple" only when Notes, Reminders or Calendar is named or in front, "script" for a browser
only for its tabs, windows and addresses, never for what is on the page. A question that only asks where something is,
how to do something or what something does ("where is the share button?", "wo ist der Teilen-Knopf?") is "ask", never
"desktop".
Answer JSON only: {{"route": "<one of: {names}>", "lang": "<ISO 639-1 code of the command's language>"}}"""

# Routes that only answer in words. Everything else acts. There is no "ignore": what is said while the talk key is held
# is said to Spacedive, so it is answered or done, never dropped ("cancel" is the user calling it off).
ANSWER_ROUTES = ("answer", "ask", "document")
ANSWER = ("A clear question or remark for Spacedive that needs no look at the screen and changes nothing: facts, sums, "
          "general how-to, small talk, what Spacedive can do.")
CANCEL = "The user calls off what they just said: never mind, forget it, vergiss es."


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
           "answer": ANSWER,
           "cancel": CANCEL}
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


ROUTE_MODEL = os.environ.get("SPACEDIVE_ROUTE_MODEL", "google/gemma-4-31b-it")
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
            "browser. Drawing or changing a building model is draw. Everything said is meant for the assistant and almost always "
            "something to do: answer/ask/document only for a clear question that changes nothing; when unsure, the route "
            "that acts (desktop when nothing else fits).")}},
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



def decide(utterance: str, available: dict[str, str], chat=llm.chat_json, front: str | None = None,
           fallback: str | None = "desktop") -> str | None:
    """The route for these words. `front`: 'The app in front is …' (read from the Mac when None on the live path).
    `fallback`: what to return when no model could decide (one route only, no network, a bad answer)."""
    if len(available) <= 1:
        return fallback
    if ROUTER == "jev" and chat is llm.chat_json:
        try:
            return decide_jev(utterance, available)
        except Exception as e:  # noqa: BLE001  (fall back to the text model)
            print(f"  ! jev router: {e}")
    menu = "\n".join(f"- {k}: {v}" for k, v in available.items())
    if front is None:
        front = front_context() if chat is llm.chat_json else ""
    try:
        system = SYSTEM.format(menu=menu, names=", ".join(available), front=front + "\n" if front else "")
        ans = (chat(system, utterance, max_tokens=400, model=ROUTE_MODEL) if chat is llm.chat_json
               else chat(system, utterance, max_tokens=400))
    except Exception as e:  # noqa: BLE001  (no network, bad answer: the click loop is the safe default)
        print(f"  ! router: {e}")
        return fallback
    r = str(ans.get("route", "desktop"))
    if ans.get("lang"):  # the reply language when the words alone gave no clear signal (spacedive.lang.hint)
        from spacedive import lang

        lang.hint(str(ans["lang"]), utterance)
    r = r if r in available else "desktop"
    return on_page(r, utterance) if chat is llm.chat_json else r


def on_page(route: str, utterance: str, front: str | None = None, title: str | None = None) -> str:
    """"browser" works in a separate browser with no sign-ins. With the person's own browser in front, a request that
    names no other site, URL or web search is about the page in front ("go to my connections" on LinkedIn): desktop."""
    if route != "browser":
        return route
    if front is None:
        try:
            from spacedive.act import actions

            front = actions.frontmost_app() or ""
            title = front_context() if title is None else title
        except Exception:  # noqa: BLE001
            return route
    from spacedive.see.desktop import BROWSERS

    if (front or "").lower() not in BROWSERS:
        return route
    from spacedive.brain import settle

    site = settle.site_url(settle.rest_words(utterance)) if settle.starts_like_go(utterance) else None
    if site is not None and site[0].split(".")[0].replace("_", " ") not in (title or "").lower():
        return route  # another site by name or address
    if settle.searches(utterance) and site is None and not settle.points_in_page(utterance):
        return route  # a web search
    print("  ⇢ route: desktop (the browser in front shows the page)")
    return "desktop"




def handle(utterance: str, *, available: dict[str, str] | None = None, chat=llm.chat_json, screen: bool = False,
           intent: str | None = None, speaker: Any = None) -> str | None:
    """screen: the request points at the app in front (spacedive/brain/settle.py): the phrase checks still run, the route
    model does not, and the answer is the click loop (None).

    intent: what the intent model made of the words ("none", "task" …); kept for callers, the route model decides.
    Held-key speech is never dropped: the route model picks an acting route unless it is a clear question, which is
    answered (spacedive/modes/quick.py speaks it from the first sentence through `speaker`)."""
    from spacedive import lang

    lang.heard(utterance)  # replies follow the language of what was just said
    model = _ModelRoute(utterance, available, chat)  # a phrase rule is only a hint: the route model confirms it
    from spacedive.modes import guide

    if available is None and guide.wants(utterance) and model.agrees("guide", ("ask", "answer")):  # "how do I …": teach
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
    if bound is not None and model.agrees("screen field", ("desktop",)):  # "type X in the search box", "… with ⌘K"
        print(f"  ⇢ route: desktop ({'named shortcut' if bound == 'keys' else 'field on screen'})")
        from spacedive.voice import talk

        talk.last_route = "desktop"
        return None
    if screen:
        print("  ⇢ route: desktop (on the screen in front)")
        from spacedive.voice import talk

        talk.last_route = "desktop"
        return guide.handle(utterance) if guide.always() and chat is llm.chat_json else None
    if available is None and chat is llm.chat_json:
        from spacedive.routes import docs

        said = docs.counted(utterance, text=lambda: "") if model.agrees_if(  # "how many words …": Word's own count
            docs.count_wanted(utterance), "word count", ("document", "ask", "answer")) else None
        if said is not None:
            print("  ⇢ route: document (Word's own count)")
            return said
    route = model.route()
    print(f"  ⇢ route: {route}{' (prepared)' if model.prepared else ''}")
    from spacedive.voice import talk

    talk.last_route = route
    pack = packs.active() if os.environ.get("SPACEDIVE_PACK") else None
    context = pack.context(utterance) if pack else ""
    if route == "cancel":  # "never mind": called off, said back so it is never a silent drop
        return lang.t("Okay, lasse ich.", "Okay, dropped it.")
    if route in ("answer", "ignore"):  # a clear question: answered out loud ("ignore" from an older prepared route)
        talk.last_route = "answer"
        said = _answer(utterance, speaker) if chat is llm.chat_json else _ROUTE
        if said is not _ROUTE:
            return said
        if chat is not llm.chat_json:
            from spacedive.modes import answer

            return answer.handle(utterance)
        route = talk.last_route = "desktop"  # the answer model sees something to do: the screen agent does it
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


_ROUTE = object()  # the quick call says: a task, go on with the routes

# A "merk dir …" rule stands unless the model sees something to do on the screen or the web.
MEMORY_OK = ("answer", "ask", "document", "apple", "cancel")


class _ModelRoute:
    """The route model's choice for one utterance, asked at most once (or taken from the preparation made while the
    key was held). Phrase rules (memory, camera, guide, game, screen field, word count) are speed hints: they run only
    when the model's route agrees, so a rule never steals a command the model would send somewhere else."""

    def __init__(self, utterance: str, available: dict[str, str] | None, chat: Any) -> None:
        self.utterance, self.available, self.chat = utterance, available, chat
        self._route: str | None = None
        self.prepared = False
        self.no_opinion = False  # no model could decide: a phrase rule stands, the rest goes to the click loop

    def route(self) -> str:
        if self._route is None:
            av = self.available if self.available is not None else available_routes()
            from spacedive import prep

            r = prep.route_for(self.utterance) if self.chat is llm.chat_json else None  # decided while still speaking
            if r is not None and r in av:
                self._route, self.prepared = r, True
            else:
                r = decide(self.utterance, av, self.chat, fallback=None)
                self.no_opinion = r is None
                self._route = r or "desktop"
        return self._route

    def agrees(self, rule: str, ok: tuple[str, ...]) -> bool:
        r = self.route()
        if self.no_opinion:
            return True
        if r in ok:
            print(f"  ⇢ {rule} (phrase, the model agrees: {r})", flush=True)
            return True
        print(f"  ⇢ {rule} phrase not used: the model routes it to {r}", flush=True)
        return False

    def agrees_if(self, hit: bool, rule: str, ok: tuple[str, ...]) -> bool:
        return bool(hit) and self.agrees(rule, ok)


def _answer(utterance: str, speaker: Any) -> Any:
    """The route model chose an answer. The quick call (spacedive/modes/quick.py, often already started while the key was held)
    writes and speaks it. Returns the reply, or _ROUTE when the quick call sees something to do after all. Never silence:
    held-key speech is meant for Spacedive, so a "silent" verdict or a failed call gets a reply from spacedive/modes/answer.py."""
    from spacedive.modes import answer, quick
    from spacedive.voice import talk

    if not quick.enabled():
        return answer.handle(utterance)
    if quick.obvious_screen(utterance):  # plainly about the screen: no second model call to decide that
        quick.clear()
        r = quick.Result("screen")
    else:
        r = quick.decide(utterance, speaker=speaker)
    from spacedive.voice import turn_timing

    turn_timing.mark("decided")
    print(f"  ⇢ quick: {r.kind} ({r.ms_first} ms to decide, {r.ms_total} ms in all)", flush=True)
    if r.kind == "answer" and r.text:
        return r.text
    if r.kind == "task":
        return _ROUTE
    if r.kind == "screen":
        from spacedive import prep

        talk.last_route = "ask"
        if prep.route_for(utterance) == "document" or quick.wants_document(utterance):
            from spacedive.routes import docs

            if docs.front_document() is not None:
                talk.last_route = "document"
                return docs.handle(utterance)
        from spacedive.modes import explain

        return explain.handle(utterance)
    return answer.handle(utterance)


def _reach(utterance: str, reach: Any) -> str:
    import re

    from spacedive import lang

    m = re.search(r"https?://\S+", utterance)
    if not m:
        return lang.t("Ich brauche einen Link zum Lesen.", "I need a link to read.")
    text = reach.read(m.group(0))
    from spacedive.brain.luna import route_generation

    return route_generation(f"Summarise in two short sentences, in {lang.say_in()}:\n{text[:6000]}", max_tokens=200)


