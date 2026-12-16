"""Cheap Codex-style computer use: AX observe → Spacedive picks one act → observe again.

No vision model. No app switching. Cap 4 steps. Luna only for write_prose when asked.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from spacedive import config
from spacedive.act.tools import (
    EXECUTORS,
    LoopState,
    MAX_TOOL_STEPS,
    catalog_for_goal,
    clickables,
    fillables,
    key_choices,
    observe_front,
    prose_kinds,
    screen_summary,
    scroll_choices,
    text_spans,
)


STALE_RETRIES = 3  # times in one run a changed screen is told back to the model before the run stops


def _history_blob(history: list[dict[str, Any]]) -> str:
    if not history:
        return "(none yet)"
    return "\n".join(f"step {h['step']}: {h['tool']} → {h['observation'][:200]}" for h in history)


def _choose_action(state: LoopState, client: httpx.Client, screen_blob: str) -> dict[str, Any]:
    criteria = catalog_for_goal(state.goal)
    # Drop write_prose unless goal clearly asks for generated sentences.
    low = state.goal.lower()
    wants_prose = any(w in low for w in ("say whether", "summarize", "write a", "in sentences", "prose"))
    if not wants_prose:
        criteria.pop("write_prose", None)
    clicks = clickables(state)
    fills = fillables(state)
    keys = key_choices(state)
    scrolls = scroll_choices(state)
    spans = text_spans(state.goal)

    questions: dict[str, Any] = {
        "action": {
            "type": "choice",
            "instructions": (
                "Computer-use step. `goal` is the task. `screen` is an Accessibility "
                "snapshot of the app ALREADY in front — do not ask to switch apps. "
                "`history` is prior actions. Pick ONE next action that advances the goal "
                "on this screen: click, type, key, scroll, or done. "
                "Never open Excel, PowerPoint, Notes, TextEdit, or System Settings. "
                "done when the goal is satisfied or no useful control remains."
            ),
            "criteria": criteria,
        },
        "point_target": {
            "type": "choice",
            "instructions": "Assume action is point. Which control should the user be shown?",
            "criteria": clicks if clicks else fills,
        },
        "click_target": {
            "type": "choice",
            "instructions": "Assume action is click. Which control id?",
            "criteria": clicks,
        },
        "type_target": {
            "type": "choice",
            "instructions": "Assume action is type. Which editable field id?",
            "criteria": fills,
        },
        "type_text": {
            "type": "choice",
            "instructions": "Assume action is type. Which text span from the goal?",
            "criteria": spans,
        },
        "key_target": {
            "type": "choice",
            "instructions": "Assume action is key. Which key?",
            "criteria": keys,
        },
        "scroll_target": {
            "type": "choice",
            "instructions": "Assume action is scroll. Which scroll id?",
            "criteria": scrolls,
        },
        "prose_kind": {
            "type": "choice",
            "instructions": "Assume action is write_prose. Which kind?",
            "criteria": prose_kinds(),
        },
    }

    payload = {
        "state": {
            "goal": state.goal,
            "screen": screen_blob,
            "context": state.context or "(none)",
            "history": _history_blob(state.history),
            "step": len(state.history) + 1,
            "max_steps": MAX_TOOL_STEPS,
        },
        "model": config.SPACEDIVE_MODEL,
        "questions": questions,
    }
    t0 = time.perf_counter()
    r = client.post(config.TYPESAFE_URL, json=payload)
    r.raise_for_status()
    data = r.json()
    ms = int((time.perf_counter() - t0) * 1000)
    ans = data["answers"]
    action = ans["action"]["choice"]
    conf = float(ans["action"]["confidence"])
    if action not in criteria:
        action = "done" if "done" in criteria else next(iter(criteria))
    args: dict[str, Any] = {}
    if action == "point":
        args["element"] = ans["point_target"]["choice"]
    elif action == "click":
        args["element"] = ans["click_target"]["choice"]
    elif action == "type":
        args["element"] = ans["type_target"]["choice"]
        tkey = ans["type_text"]["choice"]
        args["text"] = spans.get(tkey, "")
    elif action == "key":
        args["key"] = ans["key_target"]["choice"]
    elif action == "scroll":
        args["element"] = ans["scroll_target"]["choice"]
    elif action == "write_prose":
        args["prose_kind"] = ans["prose_kind"]["choice"]
    return {"tool": action, "args": args, "confidence": conf, "latency_ms": ms}


def run_tool_loop(goal: str, *, quiet: bool = True) -> dict[str, Any]:
    """AX observe → closed act → re-observe. Cap 4. Does not change front app to start."""
    del quiet
    state = LoopState(goal=goal.strip())
    if not state.goal:
        raise ValueError("Empty goal")
    from spacedive import packs

    pack = packs.active()
    if pack is not None:
        state.context = pack.context(state.goal)
    if not config.TYPESAFE_API_KEY:
        raise SystemExit("OPENROUTER_API_KEY / TYPESAFE_API_KEY is not set")

    client = httpx.Client(
        timeout=25.0,
        headers={
            "Authorization": f"Bearer {config.TYPESAFE_API_KEY}",
            "Content-Type": "application/json",
        },
        http2=False,
    )
    trace: list[dict[str, Any]] = []
    status = "running"
    stale_left = STALE_RETRIES
    try:
        from spacedive import control

        for step in range(1, MAX_TOOL_STEPS + 1):
            if control.cancelled():
                status = "stopped"
                break
            screen = observe_front(state)
            blob = screen_summary(screen)
            print(f"  ⌕ {blob[:200]}")
            try:
                decision = _choose_action(state, client, blob)
            except Exception as e:  # noqa: BLE001  (model down, bad answer: the run ends with a reason, not a crash)
                status = "failed"
                print(f"  ! choosing the next step failed: {e}")
                trace.append({"step": step, "tool": "(choose)", "args": {}, "observation": f"FAILED: {e}"[:500],
                              "luna": False, "next": "stop"})
                break
            tool = decision["tool"]
            args = decision["args"]
            print(
                f"  → step {step}: {tool}({', '.join(f'{k}={v!r}' for k, v in args.items())}) "
                f"conf={decision['confidence']:.2f} {decision['latency_ms']}ms"
            )
            if tool == "done":
                trace.append(
                    {"step": step, "tool": tool, "args": args, "observation": "done", "next": "stop"}
                )
                print("  ✓ done")
                status = "done"
                break
            executor = EXECUTORS.get(tool)
            if executor is None:
                obs, luna = f"Unknown action {tool}", False
            else:
                try:
                    result = executor(state, args)
                    obs, luna = result.observation, result.luna_called
                except Exception as e:  # noqa: BLE001
                    from spacedive.see.desktop import StaleScreen

                    if isinstance(e, StaleScreen) and stale_left > 0:
                        # Nothing was sent: the screen moved under the decision (or the step was refused with a
                        # reason). Tell the model and look again, instead of ending the run.
                        stale_left -= 1
                        obs, luna = f"The screen changed: {e} Look again.", False
                        entry = {"step": step, "tool": tool, "args": args, "observation": obs[:500], "luna": luna,
                                 "next": "(pending)"}
                        state.history.append(entry)
                        trace.append(entry)
                        print(f"  · {obs[:220]}")
                        continue
                    obs, luna = f"FAILED: {e}", False
                    print(f"  ! {obs}")
                    status = "failed"
                    trace.append(
                        {
                            "step": step,
                            "tool": tool,
                            "args": args,
                            "observation": obs[:500],
                            "luna": luna,
                            "next": "stop",
                        }
                    )
                    break
            entry = {
                "step": step,
                "tool": tool,
                "args": args,
                "observation": obs[:500],
                "luna": luna,
                "next": "(pending)",
            }
            state.history.append(entry)
            trace.append(entry)
            print(f"  ✓ {tool}: {obs.replace(chr(10), ' ')[:220]}")
            if state.pointed:
                entry["next"] = "stop"
                status = "done"
                break
            if state.denied:
                entry["next"] = "stop"
                status = "not_approved"
                print("  ✋ not approved, stopping")
                break
        else:
            status = "capped"
            print(f"  ! capped at {MAX_TOOL_STEPS} steps")
    finally:
        client.close()

    for i, row in enumerate(trace):
        if row.get("next") == "(pending)":
            row["next"] = trace[i + 1]["tool"] if i + 1 < len(trace) else (
                "done" if status == "done" else status
            )

    return {
        "goal": state.goal,
        "status": status,
        "trace": trace,
        "luna_called": state.luna_called,
        "steps": len(trace),
    }
