"""Browser tasks by voice: look at the page (accessibility tree with refs), pick one step, do it, look again.

Same observe → act loop as the desktop, on Vercel's agent-browser. Clicks and fills go through the broker
(risky ones such as send/submit/pay ask first); reading and opening pages are free.
"""
from __future__ import annotations

import json
from typing import Any

from spacedive import lang
from spacedive.brain import llm
from spacedive.routes.browser import Browser, BrowserError

MAX_STEPS = 10
SYSTEM = """You drive a web browser for one spoken request (in any language). Each turn you see the page as an
accessibility tree: lines like `- button "Suchen" [ref=e5]`. Pick ONE next step. Answer JSON only:
{"action": "open|click|fill|press|scroll|done", "url": "...", "ref": "e5", "text": "...", "key": "Enter", "say": "..."}
- open: needs url (add https:// if missing). click: needs ref. fill: needs ref and text. press: needs key (Enter, Tab).
  scroll: text = up or down. done: the request is finished or cannot be done; `say` = one short sentence in
  <LANG> telling the person what happened.
- Use refs only from the current tree. Never type passwords or payment data. Stop with done when the goal is reached."""


def step(goal: str, tree: str, history: list[str], context: str = "", chat=llm.chat_json) -> dict[str, Any]:
    return chat(SYSTEM.replace("<LANG>", lang.say_in()), {"goal": goal, "context": context, "history": history[-6:], "page": tree[:6000]}, max_tokens=800)


def run(goal: str, *, browser: Browser | None = None, context: str = "", chat=llm.chat_json, attached: bool = False) -> str:
    """attached: the browser already shows a page (an Electron app over CDP), so read it before the first step."""
    own = browser is None
    b = browser or Browser()
    history: list[str] = []
    tree = ""
    from spacedive import control

    for n in range(1, MAX_STEPS + 1):
        if control.cancelled():
            return lang.t("Gestoppt.", "Stopped.")
        try:
            tree = b.snapshot_text() if (history or attached) else "(no page open yet)"
            act = step(goal, tree, history, context, chat)
            kind = str(act.get("action", "done"))
            if kind == "done":
                return str(act.get("say") or lang.t("Erledigt.", "Done."))
            if kind == "open":
                b.open(str(act["url"]))
            elif kind == "click":
                b.snapshot() if not b.last else None
                b.click(str(act["ref"]))
            elif kind == "fill":
                b.fill(str(act["ref"]), str(act.get("text", "")))
            elif kind == "press":
                b.press(str(act.get("key", "Enter")))
            elif kind == "scroll":
                b.scroll("up" if act.get("text") == "up" else "down")
            else:
                return lang.t("Das habe ich nicht verstanden.", "I didn't understand that.")
            history.append(f"{n}. {kind} {json.dumps({k: v for k, v in act.items() if k not in ('action', 'say')}, ensure_ascii=False)}")
            print(f"  ▶ browser {history[-1]}")
            if kind in ("click", "fill", "press"):
                b.snapshot()  # refs change after every step
        except BrowserError as e:
            if "Not approved" in str(e):
                return lang.t("Abgebrochen.", "Cancelled.")
            if str(e) == "timed out":  # the browser hangs: end the run and its session, so the next run starts fresh
                if own and not attached:
                    b.close()
                return lang.t("Der Browser hat nicht mehr geantwortet.", "The browser stopped answering.")
            history.append(f"{n}. error {str(e)[:120]}")
            print(f"  ! browser {history[-1]}")
        except (KeyError, ValueError) as e:
            history.append(f"{n}. bad step {e}")
    return lang.t("Das habe ich in zehn Schritten nicht geschafft.", "I couldn't do that in ten steps.")
