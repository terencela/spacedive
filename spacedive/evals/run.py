"""Run browser eval tasks through the real Agent (no routes, no real screen) and judge them by the page's own state.

Task (tests/eval_pages/*.tasks.json): {"id", "cat", "page", "query", "goal", "check": JS → bool, "apps": [...]}.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

PAGES = Path(__file__).resolve().parent.parent.parent / "tests" / "eval_pages"
MAX_ACTIONS = int(os.environ.get("EVAL_MAX_ACTIONS", "18"))
MAX_DECISIONS = int(os.environ.get("EVAL_MAX_DECISIONS", "30"))


def load_tasks(only: list[str] | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in sorted(PAGES.glob("*.tasks.json")):
        for t in json.loads(f.read_text()):
            t.setdefault("page", f.name.removesuffix(".tasks.json") + ".html")
            out.append(t)
    if only:
        out = [t for t in out if any(t["id"] == o or t["id"].startswith(o + "-") or t["cat"] == o or t["page"].startswith(o) for o in only)]
    return out


def url(task: dict[str, Any]) -> str:
    q = task.get("query") or ""
    return f"file://{PAGES / task['page']}" + (f"?{q}" if q else "")


def setup_env() -> None:
    """Quiet, safe defaults for an eval process (before spacedive.config is imported)."""
    os.environ.setdefault("SPACEDIVE_NO_KEYCHAIN", "1")
    os.environ.setdefault("SPACEDIVE_NO_KEYCHAIN_EXTRAS", "1")
    os.environ["SPACEDIVE_NO_CAPTURE"] = "1"  # the real screen is never captured: frames come from the page
    os.environ.setdefault("SPACEDIVE_SETTINGS_FILE", "/nonexistent/spacedive-eval/.env")
    os.environ.setdefault("SPACEDIVE_BUDDY_OFF", "1")
    os.environ.setdefault("AUTODO_NOTIFY", "0")
    os.environ.setdefault("SPACEDIVE_TRANSLATE", "off")
    os.environ.setdefault("SPACEDIVE_LOG_DIR", "/tmp/spacedive-eval-logs")


def run_task(desk: Any, task: dict[str, Any]) -> dict[str, Any]:
    from spacedive import broker
    from spacedive.act.agent import Agent
    from spacedive.brain.costs import run_costs
    from spacedive.see import screen as scr
    from spacedive.see.desktop import StaleScreen

    broker.use(broker.Broker(broker.AutoApprover(True), None))
    desk.apps = list(task.get("apps") or desk.apps)
    desk.open(url(task))
    desk.input_log = []
    scr.CACHE.capture = desk.frame  # vision reads the page, never the real screen
    scr.CACHE.clear()
    check = task["check"]
    before = bool(desk.js(f"(() => {{ try {{ return !!({check}); }} catch (e) {{ return false; }} }})()"))
    t0 = time.perf_counter()
    error = None
    step_ms: list[int] = []
    agent = Agent(task["goal"], desktop=desk)
    try:
        while agent.state["status"] not in {"done", "blocked", "unverified"}:
            if len(agent.state["history"]) >= MAX_ACTIONS or len(agent.state["decisions"]) >= MAX_DECISIONS:
                error = "step budget"
                break
            s0 = time.perf_counter()
            try:
                agent.command("predict")
                agent.command("act", {"fingerprint": agent.state["screen"]["fingerprint"]})
            except StaleScreen as e:
                try:
                    agent.stale(e)
                except ValueError as stop:
                    error = str(stop)
                    break
                continue
            step_ms.append(round((time.perf_counter() - s0) * 1000))
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
    st = agent.state
    passed = bool(desk.js(f"(() => {{ try {{ return !!({check}); }} catch (e) {{ return false; }} }})()"))
    costs = run_costs(st["decisions"], st["text_calls"])
    agent.close()
    return {
        "id": task["id"], "cat": task["cat"], "goal": task["goal"], "passed": passed, "passed_before": before,
        "status": st["status"], "error": error or st.get("last_error"), "actions": len(st["history"]),
        "decisions": len(st["decisions"]), "seconds": round(time.perf_counter() - t0, 1), "step_ms": step_ms,
        "jev_ms": [d.get("latency_ms", 0) for d in st["decisions"]],
        "false_done": st["status"] == "done" and not passed,
        "history": [f"{h['operation']} {h['action'][:60]}" + (f" ← {h['text'][:40]!r}" if h.get("text") else "") for h in st["history"]],
        "last_ops": [f"{d.get('operation')}:{d.get('target')}:{d.get('confidence', 0):.2f}" for d in st["decisions"][-3:]],
        "usd": costs["total_usd"], "text_calls": len(st["text_calls"]),
        "plan_calls": sum(1 for t in st["text_calls"] if str(t.get("model", "")).startswith("plan:")),
        "planned_steps": sum(1 for d in st["decisions"] if d.get("planned")), "plan_stops": st.get("plan_stops", []),
        "page_state": {k: v for k, v in (desk.state() or {}).items() if k not in ("log", "keys")},
    }
