"""Codex-style computer use catalog: act on whatever app is ALREADY front.

Default actions: click, type, key, scroll, done.
AX snapshot via Desktop.observe — no vision model.
Spacedive (typesafe/jev-1.13) picks one closed action. Luna only for write_prose when asked.

Office tools (read_spreadsheet / write_spreadsheet / show_deck) are gated: they refuse
Never open Notes / TextEdit / System Settings from this catalog.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from spacedive import lang
from spacedive.brain.brain import text_candidates

MAX_TOOL_STEPS = 4

# Default closed set — general computer use on the front app only.
TOOL_CRITERIA: dict[str, str] = {
    "point": "Show the user where a control is, without clicking. Use for 'where is…', 'wo ist…', 'how do I…', 'wie mache ich…'",
    "click": "Click one indexed control from the current AX snapshot of the front app",
    "type": "Type text into one indexed editable field from the current AX snapshot",
    "key": "Press one key or shortcut on the front app (enter, escape, tab, arrows, …)",
    "scroll": "Scroll the front window up or down",
    "write_prose": "Only when the user asked for generated sentences — Luna writes prose",
    "done": "Goal is finished; stop",
}

_BLOCKED_APPS = {
    "notes",
    "textedit",
    "system settings",
    "system preferences",
    "microsoft excel",
    "microsoft powerpoint",
}


@dataclass
class ToolResult:
    observation: str
    luna_called: bool = False
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoopState:
    goal: str
    history: list[dict[str, Any]] = field(default_factory=list)
    last_ui: dict[str, Any] | None = None
    luna_called: bool = False
    desktop: Any = None
    denied: bool = False
    pointed: bool = False
    context: str = ""


def catalog_for_goal(goal: str) -> dict[str, str]:
    """The default closed set of computer-use actions."""
    return dict(TOOL_CRITERIA)


def _desktop(state: LoopState):
    if state.desktop is None:
        from spacedive.see.desktop import Desktop

        # Empty apps list → Desktop.observe will not append open_app targets.
        state.desktop = Desktop(apps=[])
    return state.desktop


def observe_front(state: LoopState) -> dict[str, Any]:
    """AX snapshot of the already-front app. Does not change frontmost."""
    desk = _desktop(state)
    screen = desk.observe(screenshot=False)
    # Strip any open_app leftovers — we never switch apps in this loop.
    screen = {
        **screen,
        "actions": [a for a in screen.get("actions", []) if a.get("kind") != "open_app"],
    }
    from spacedive.brain import multimodal

    screen = multimodal.enrich(screen, state.goal)  # on-device vision elements can be pointed at / clicked too
    state.last_ui = screen
    return screen


def screen_summary(screen: dict[str, Any]) -> str:
    app = screen.get("app") or "?"
    title = (screen.get("title") or "")[:60]
    acts = [a for a in screen.get("actions", []) if a.get("kind") in ("click", "fill", "key", "scroll")]
    sample = ", ".join(
        f"{a.get('id')}:{(a.get('label') or a.get('role') or '')[:36]}" for a in acts[:10]
    )
    return f"AX {app} «{title}» — {len(acts)} acts. {sample or '(none)'}"


def clickables(state: LoopState) -> dict[str, str]:
    screen = state.last_ui
    if not screen:
        return {"none": "No snapshot yet"}
    out: dict[str, str] = {}
    for a in screen.get("actions", []):
        if a.get("kind") != "click":
            continue
        eid = a.get("id") or ""
        out[eid] = f"click: {(a.get('label') or a.get('role') or eid)[:80]}"
        if len(out) >= 40:
            break
    return out or {"none": "No clickable controls"}


def fillables(state: LoopState) -> dict[str, str]:
    screen = state.last_ui
    if not screen:
        return {"none": "No snapshot yet"}
    out: dict[str, str] = {}
    for a in screen.get("actions", []):
        if a.get("kind") != "fill":
            continue
        eid = a.get("id") or ""
        out[eid] = f"type: {(a.get('label') or a.get('role') or eid)[:80]}"
        if len(out) >= 30:
            break
    return out or {"none": "No editable fields"}


def key_choices(state: LoopState) -> dict[str, str]:
    screen = state.last_ui
    if not screen:
        return {"none": "No snapshot yet"}
    out: dict[str, str] = {}
    for a in screen.get("actions", []):
        if a.get("kind") != "key":
            continue
        key = a.get("key") or ""
        out[key] = (a.get("label") or key)[:100]
    return out or {"none": "No keys offered"}


def scroll_choices(state: LoopState) -> dict[str, str]:
    screen = state.last_ui
    if not screen:
        return {"none": "No snapshot yet"}
    out: dict[str, str] = {}
    for a in screen.get("actions", []):
        if a.get("kind") != "scroll":
            continue
        eid = a.get("id") or ""
        out[eid] = a.get("label") or eid
    return out or {"none": "No scroll offered"}


def text_spans(goal: str) -> dict[str, str]:
    cands = text_candidates(goal)
    if not cands:
        cands = {"c0": goal.strip() or "(nothing)"}
    return cands


def _approved(state: LoopState, kind: str, action: dict[str, Any], detail: str = "") -> bool:
    from spacedive import broker

    ok = broker.get().check(kind, str(action.get("label") or action.get("id") or kind), app=str((state.last_ui or {}).get("app") or ""), detail=detail)
    state.denied = state.denied or not ok
    return ok


def exec_point(state: LoopState, args: dict[str, Any]) -> ToolResult:
    from spacedive import pointer

    eid = args.get("element") or "none"
    if eid == "none" or not state.last_ui:
        return ToolResult("point needs an AX element id from the current snapshot.")
    target = pointer.Point(eid)
    rect = pointer.resolve(target, state.last_ui)
    if rect is None:
        return ToolResult(f"No element {eid} to point at.")
    label = pointer.label_for(target, state.last_ui)
    pointer.show(rect, label)
    state.pointed = True
    return ToolResult(f"Pointed at {eid} ({label[:50]}).")


def exec_click(state: LoopState, args: dict[str, Any]) -> ToolResult:
    eid = args.get("element") or "none"
    if eid == "none" or not state.last_ui:
        return ToolResult("click needs an AX element id from the current snapshot.")
    action = next((a for a in state.last_ui.get("actions", []) if a.get("id") == eid), None)
    if action is None or action.get("kind") != "click":
        return ToolResult(f"No clickable element {eid}.")
    if not _approved(state, "click", action):
        return ToolResult(f"Not approved: click {eid}.")
    from spacedive.pointer import buddy

    buddy.get().fly_before_act(action)
    if action.get("source") == "vision":
        _desktop(state).click_at(action["at"]["x"], action["at"]["y"], state.last_ui)
    else:
        _desktop(state).act(action, state.last_ui)
    return ToolResult(f"Clicked {eid} ({(action.get('label') or '')[:50]}).")


def exec_type(state: LoopState, args: dict[str, Any]) -> ToolResult:
    eid = args.get("element") or "none"
    text = (args.get("text") or "").strip()
    if eid == "none" or not state.last_ui:
        return ToolResult("type needs an AX element id from the current snapshot.")
    if not text:
        return ToolResult("Empty text.")
    action = next((a for a in state.last_ui.get("actions", []) if a.get("id") == eid), None)
    if action is None or action.get("kind") != "fill":
        return ToolResult(f"No fillable element {eid}.")
    if not _approved(state, "type", action, detail=text):
        return ToolResult(f"Not approved: type into {eid}.")
    from spacedive.pointer import buddy

    buddy.get().fly_before_act(action, lang.t("Tippen", "Type"))
    _desktop(state).act(action, state.last_ui, text=text)
    return ToolResult(f"Typed into {eid}: {text[:80]!r}.")


def exec_key(state: LoopState, args: dict[str, Any]) -> ToolResult:
    key = args.get("key") or "none"
    if key == "none" or not state.last_ui:
        return ToolResult("key needs a key id from the current snapshot.")
    action = next(
        (a for a in state.last_ui.get("actions", []) if a.get("kind") == "key" and a.get("key") == key),
        None,
    )
    if action is None:
        return ToolResult(f"No key {key}.")
    if not _approved(state, "key", action):
        return ToolResult(f"Not approved: key {key}.")
    _desktop(state).act(action, state.last_ui)
    return ToolResult(f"Pressed {key}.")


def exec_scroll(state: LoopState, args: dict[str, Any]) -> ToolResult:
    eid = args.get("element") or "none"
    if eid == "none" or not state.last_ui:
        return ToolResult("scroll needs a scroll id from the current snapshot.")
    action = next((a for a in state.last_ui.get("actions", []) if a.get("id") == eid), None)
    if action is None or action.get("kind") != "scroll":
        return ToolResult(f"No scroll {eid}.")
    _desktop(state).act(action, state.last_ui)
    return ToolResult(f"Scrolled {eid}.")


def exec_write_prose(state: LoopState, args: dict[str, Any]) -> ToolResult:
    from spacedive.brain.luna import route_generation

    hist = "\n".join(f"- {h['tool']}: {h['observation']}" for h in state.history[-6:])
    prompt = (
        "Write two short plain sentences answering the user's goal using only these "
        f"observations.\nGoal: {state.goal}\nObservations:\n{hist or '(none)'}"
    )
    text = route_generation(prompt, max_tokens=220)
    state.luna_called = True
    return ToolResult(f"Luna: {text}", luna_called=True, extras={"prose": text})


def exec_done(state: LoopState, args: dict[str, Any]) -> ToolResult:
    return ToolResult("done")


EXECUTORS: dict[str, Callable[[LoopState, dict[str, Any]], ToolResult]] = {
    "point": exec_point,
    "click": exec_click,
    "type": exec_type,
    "key": exec_key,
    "scroll": exec_scroll,
    "write_prose": exec_write_prose,
    "done": exec_done,
}


def prose_kinds() -> dict[str, str]:
    return {
        "short_summary": "Two-sentence answer to the goal from observations",
    }
