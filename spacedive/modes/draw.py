"""Drawing mode: Spacedive for BimCraft. Speech → a plan of BimCraft tool calls → BimCraft draws.

"Füg 5 Türen hinzu" reads the model (walls with ends and lengths, doors, windows), asks a fast text
model for the tool calls (placing doors with offsets that fit the walls), runs them one by one in
BimCraft (each its own undo step) and says what it did. The big Spacedive keeps everything else.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx

from spacedive import broker, lang, local

# gpt-6-luna with reasoning off: ~1-2 s per plan (gemini-3.8-flash: 5-8 s, its reasoning cannot be turned off). Measured 14 Dec.
MODEL = os.environ.get("SPACEDIVE_DRAW_MODEL", "openai/gpt-6-luna")
REASONING = os.environ.get("SPACEDIVE_DRAW_REASONING", "none")  # none | minimal | low | off (= send nothing)
BASE = os.environ.get("TEXT_MODEL_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
ALLOWED = {"walls_add", "opening_add", "floor_add", "levels_add", "grid_add", "undo", "selection_set", "elements_isolate"}
MAX_CALLS = 40

SYSTEM = """You turn one spoken drawing request (in any language) into BimCraft tool calls.
Units are millimetres; points are [x, y] in the level plan (x east, y north).
Rules:
- Use only these tools: {tools}. Arguments must match their schemas exactly.
- Doors/windows: opening_add with the wall's GlobalId from `walls`. Choose offsets so each opening fits inside its wall
  (offset + width <= wall length), keeps >= 300 mm from both wall ends and does not overlap existing or new openings
  on the same wall (default door width 900 mm, window 1200 mm unless the person says otherwise). Spread several openings
  over different walls when that is natural.
- "Raum/room A by B metres" = a closed rectangle walls_add starting at [0,0] unless there are walls already: then place it
  east of the existing walls, 1000 mm apart.
- "rückgängig/undo" = the undo tool.
- If the request is not a drawing request or cannot be done, return no calls and say why in `say`.
Write `say` in {lang}.
Answer with JSON only: {{"say": "<one short sentence for the person>", "calls": [{{"tool": "...", "args": {{...}}}}]}}"""


def _key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("LUNA_API_KEY") or ""
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    return key


def _compact_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": t["name"], "description": t.get("description", "")[:400], "input": t.get("inputSchema", {})}
            for t in tools if t["name"] in ALLOWED]


def parse_plan(text: str) -> dict[str, Any]:
    from spacedive.brain.llm import parse_json

    try:
        plan = parse_json(text)
    except ValueError:
        raise ValueError("planner returned no JSON") from None
    calls = [c for c in plan.get("calls", []) if isinstance(c, dict) and c.get("tool") in ALLOWED][:MAX_CALLS]
    return {"say": str(plan.get("say") or "").replace("ß", "ss"), "calls": [{"tool": c["tool"], "args": c.get("args") or {}} for c in calls]}


def plan(utterance: str, model_state: dict[str, Any], tools: list[dict[str, Any]], client: httpx.Client | None = None) -> dict[str, Any]:
    allowed = _compact_tools(tools)
    body = {
        "model": local.text_model() if local.enabled() else MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM.format(tools=", ".join(t["name"] for t in allowed), lang=lang.say_in())},
            {"role": "user", "content": json.dumps({"request": utterance, "model": model_state, "tools": allowed}, ensure_ascii=False)},
        ],
        "temperature": 0,
        "max_tokens": 2500,
        "response_format": {"type": "json_object"},
    }
    if REASONING != "off" and not local.enabled():
        body["reasoning"] = {"effort": REASONING}
    c = client or httpx.Client(timeout=60)
    try:
        base, key = (local.chat_base(), "local") if local.enabled() else (BASE, _key())
        r = c.post(f"{base}/chat/completions", headers={"Authorization": f"Bearer {key}"}, json=body)
        r.raise_for_status()
        return parse_plan(r.json()["choices"][0]["message"]["content"])
    finally:
        if client is None:
            c.close()


_GUID = re.compile(r"^[0-9A-Za-z_$]{22}$")


def new_guids(output: str) -> list[str]:
    """GlobalIds of what a tool just made ({"door": "…"}, {"walls": ["…", …]}, …)."""
    try:
        data = json.loads(output)
    except (json.JSONDecodeError, TypeError):
        return []
    out: list[str] = []

    def walk(v: Any, key: str = "") -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in ("level", "type", "wall"):
                    walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and _GUID.match(v):
            out.append(v)

    walk(data)
    return out


def model_state(bc) -> dict[str, Any]:
    state = json.loads(bc.call("model_describe"))
    try:
        state["walls"] = json.loads(bc.call("walls_list"))
    except Exception as e:  # noqa: BLE001
        state["walls_error"] = str(e)[:200]
    return state


def handle(utterance: str, *, bc=None, planner=plan) -> str:
    """Run one spoken drawing request. Returns the sentence Spacedive says."""
    from spacedive.routes import bimcraft

    bc = bc or bimcraft
    bc.start()
    _buddy_thinking()
    p = planner(utterance, model_state(bc), _tools(bc))
    print(f"  ✎ plan: {len(p['calls'])} call(s) — {p['say']}")
    done = 0
    made: list[str] = []
    from spacedive import control

    for c in p["calls"]:
        if control.cancelled():
            return lang.t("Gestoppt nach {n} Schritten.", "Stopped after {n} steps.", n=done)
        label = f"BimCraft {c['tool']} {json.dumps(c['args'], ensure_ascii=False)[:80]}"
        if not broker.get().check("mcp", label, route="bimcraft"):
            return lang.t("Abgebrochen nach {n} Schritten.", "Cancelled after {n} steps.", n=done)
        try:
            out = bc.call(c["tool"], c["args"])
            done += 1
            if c["tool"] != "undo":
                made += new_guids(out)
            print(f"  ✓ {c['tool']}: {out.replace(chr(10), ' ')[:120]}")
        except Exception as e:  # noqa: BLE001
            print(f"  ! {c['tool']}: {e}")
            return lang.t("{d} von {n} gemacht, dann Fehler: {e}", "{d} of {n} done, then an error: {e}",
                          d=done, n=len(p["calls"]), e=str(e)[:80])
    if made:
        try:  # light up what Spacedive just made: BimCraft's own selection colour
            bc.call("selection_set", {"guids": made, "mode": "replace"})
            print(f"  ✦ selected {len(made)} new element(s)")
            import threading

            threading.Thread(target=_fly_buddy, args=(bc,), daemon=True, name="draw-buddy").start()  # reply is spoken right away
        except Exception as e:  # noqa: BLE001
            print(f"  ! selection: {e}")
    return p["say"] or (lang.t("Erledigt.", "Done.") if done else lang.t("Das konnte ich nicht zeichnen.", "I couldn't draw that."))


_TOOLS: dict[int, list[dict[str, Any]]] = {}


def _tools(bc) -> list[dict[str, Any]]:
    """BimCraft's tool list does not change while it runs: ask once, not on every request."""
    key = id(bc)
    if key not in _TOOLS:
        _TOOLS[key] = bc.tools()
    return _TOOLS[key]


def _buddy_thinking() -> None:
    """Show at once that Spacedive heard you: the buddy appears with its spinner while the plan is made."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if b.available:
            b.state("thinking")
    except Exception:  # noqa: BLE001
        pass


def _fly_buddy(bc, limit: int = 8) -> None:
    """The buddy flies to each new element in the drawing (in an arc), one after another."""
    try:
        from spacedive.pointer import buddy

        b = buddy.get()
        if not b.available:
            return
        import time

        for x, y in bc.selected_screen_points()[:limit]:
            if b.point(x, y, lang.t("neu", "new")):
                time.sleep(float(os.environ.get("AUTODO_FLY_PAUSE", "0.8")))
    except Exception as e:  # noqa: BLE001  (never fail a drawing because of the show)
        print(f"  ! buddy: {e}")


def enabled() -> bool:
    return os.environ.get("SPACEDIVE_MODE", "").lower() == "bimcraft"
