"""Ask about the screen: answer briefly, point at the right control, or walk through steps.

Reads the front app through Accessibility (names, roles, positions) and, when Screen Recording
is granted, a screenshot. One vision call returns {"answer", "steps": [{"id", "say"}]}.
The buddy then points at each step's control in turn. Nothing is clicked here.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable

import httpx

from spacedive import lang, local
from spacedive.brain import llm

# gpt-6-luna, reasoning off: ~1 s with a screenshot. gemini-3.8-flash: 4-12 s (reasoning cannot be turned off). Measured 14 Dec 2026.
# The controls' text answers almost every question; a picture is sent only when there is little to read.
MODEL = os.environ.get("SPACEDIVE_EXPLAIN_MODEL", "google/gemini-3.5-flash-lite")
VISION_MODEL = os.environ.get("AUTODO_VISION_MODEL", "google/gemini-3.5-flash-lite")
FEW_CONTROLS = int(os.environ.get("SPACEDIVE_EXPLAIN_FEW", "6"))
MAX_ELEMENTS = 80
SHOT_SIDE = int(os.environ.get("SPACEDIVE_EXPLAIN_SHOT_SIDE", "768"))
STEP_PAUSE_S = float(os.environ.get("AUTODO_STEP_PAUSE", "1.6"))

SYSTEM = """You are Spacedive, a Mac assistant. The user asks about what is on their screen or how to do something in the app in front.
You get the app name, the window title, a list of on-screen controls (id, role, label) and maybe a screenshot.
Answer in {lang}, the language of the question just asked, even when the screen, the recent turns or what you know are in
another language. Spoken out loud, so keep it short: at most 12 words, the one main thing, like a friend glancing at
the screen ("Your GitHub profile in Safari, with the contribution calendar."). Never list everything visible. Longer only when the user asks for detail or steps. In German use Swiss spelling: write ss instead of ß.
If the answer is "click/use this control", add steps: each step is a control id from the list plus a few words to say.
Use only ids from the list. No steps when nothing on screen fits. At most 6 steps.
{memory}
Answer JSON only: {{"answer": "...", "steps": [{{"id": "<id>", "say": "..."}}]}}"""


def elements(screen: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for a in screen.get("actions", []):
        if a.get("kind") not in ("click", "fill", "key") or not a.get("rect"):
            continue
        out.append({"id": a.get("id"), "role": a.get("role") or a.get("kind"), "label": str(a.get("label") or "")[:80], "rect": a["rect"]})
        if len(out) >= MAX_ELEMENTS:
            break
    return out


def ask_model(question: str, app: str, title: str, els: list[dict[str, Any]], shot_b64: str = "",
              client: httpx.Client | None = None) -> dict[str, Any]:
    listing = "\n".join(f"{e['id']} | {e['role']} | {e['label']}" for e in els) or "(no controls readable)"
    text = f"App: {app}\nWindow: {title}\nControls:\n{listing}\n\nQuestion: {question}"
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    model = MODEL
    if local.enabled():  # a local vision model reads the screenshot; without one, the controls alone answer
        model = local.vision_model() or local.text_model()
        if not local.vision_model():
            shot_b64 = ""
    if len(els) >= FEW_CONTROLS and not local.enabled():
        shot_b64 = ""  # the controls say what is there: no picture, the fast text model answers
    if len(shot_b64) > 2000:  # a blank capture (no Screen Recording permission) is tiny; skip it
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{shot_b64}"}})
        if not local.enabled():
            model = VISION_MODEL
    body = {
        "model": model, "temperature": 0, "max_tokens": 700, "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": SYSTEM.format(memory="", lang=lang.say_in())},
                     {"role": "user", "content": content}],
    }
    reasoning = llm.body_reasoning(model)
    if reasoning:
        body["reasoning"] = reasoning
    if not local.enabled():
        body["provider"] = {"sort": "latency"}  # the fastest host of this model right now
        if model.startswith("google/"):
            body["reasoning"] = {"effort": "minimal", "exclude": True}
    r = (client or llm.shared_client()).post(f"{llm.base()}/chat/completions", headers={"Authorization": f"Bearer {llm.key()}"}, json=body)
    r.raise_for_status()
    return llm.parse_json(r.json()["choices"][0]["message"]["content"])


def walk(steps: list[dict[str, Any]], els: list[dict[str, Any]], point: Callable[[float, float, str], Any],
         pause: float = STEP_PAUSE_S, sleep: Callable[[float], None] = time.sleep,
         mark: Callable[[dict[str, Any], float], Any] | None = None) -> int:
    """Point at each step's control in turn, then ring it. Returns how many steps were shown.

    `point` returns when the buddy has landed (Buddy.fly_and_wait), so the ring shows beside the buddy and the pause
    starts then; before, the ring and the next step started while the buddy was still flying (0.6-1.4 s)."""
    by_id = {str(e["id"]): e for e in els}
    shown = 0
    for s in steps[:6]:
        e = by_id.get(str(s.get("id")))
        if not e:
            continue
        r = e["rect"]
        words = str(s.get("say") or e["label"])[:60]
        point(r["x"] + r["w"] / 2, r["y"] + r["h"] / 2, words)
        if mark is not None:
            mark(r, pause + 1.0, words)
        shown += 1
        sleep(pause)
    return shown


def handle(question: str, *, observe: Callable[[], dict[str, Any]] | None = None,
           screenshot: Callable[[], str] | None = None, model: Callable[..., dict[str, Any]] = ask_model,
           point: Callable[[float, float, str], Any] | None = None,
           mark: Callable[[dict[str, Any], float], Any] | None = None,
           caption: Callable[[str], Any] | None = None) -> str:
    if observe is None or screenshot is None:
        from spacedive.see.desktop import Desktop

        from spacedive import prep

        desk = Desktop(apps=[])
        # the read and the small picture taken while the key was held, else fresh ones (the menu bar read alone: 1-4 s)
        observe = observe or (lambda: prep.early_read() or desk.observe(screenshot=False))
        screenshot = screenshot or (lambda: prep.early_picture() or Desktop.screenshot(max_side=SHOT_SIDE))
    import concurrent.futures as cf

    def _shot() -> str:
        try:
            return screenshot()
        except Exception:  # noqa: BLE001  (no permission or no display: answer from the controls alone)
            return ""

    with cf.ThreadPoolExecutor(max_workers=1) as pool:  # the picture is taken while the controls are read
        pending = pool.submit(_shot)
        screen = observe()
        els = elements(screen)
        shot = pending.result()
    ans = model(question, str(screen.get("app") or ""), str(screen.get("title") or ""), els, shot)
    answer = str(ans.get("answer") or "").strip()
    steps = ans.get("steps") if isinstance(ans.get("steps"), list) else []
    if point is None:  # real use; tests pass their own point (and mark/caption)
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            point = point or (lambda x, y, label: b.fly_and_wait(x, y, label))
            mark = mark or (lambda r, secs, label="": b.ring(r, secs, label=label))
            caption = caption or b.caption
    if answer and caption is not None:
        caption(answer)
    if steps and point is not None:
        walk(steps, els, point, mark=mark)
    return answer or lang.t("Das sehe ich auf dem Bildschirm nicht.", "I don't see that on the screen.")


def debug_dump(question: str) -> str:  # `autodo ask "…"` from the terminal, prints the raw model answer
    from spacedive.see.desktop import Desktop

    desk = Desktop(apps=[])
    screen = desk.observe(screenshot=False)
    els = elements(screen)
    return json.dumps(ask_model(question, str(screen.get("app")), str(screen.get("title")), els, Desktop.screenshot()), ensure_ascii=False, indent=1)
