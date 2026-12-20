"""Spacedive as an MCP server: other agents (Claude Code, Codex, Cursor …) hand it a task over stdio.

    spacedive mcp

    claude mcp add spacedive -- spacedive mcp      # Claude Code

Tools:
    run_task     a whole task on this Mac, in the person's words: goal, optional app (every step stays in it),
                 max_steps, max_seconds, dry_run. Each step is reported as progress. Cancelling the call stops it.
    screenshot   the front window as a JPEG, password fields blacked out
    controls     the front window's controls (id, role, label, kind, frame), no field values
    status       version, whether a task runs and its steps so far, how the last one ended, permissions
    stop         stops the running task

The task runs through the same loop as a spoken or typed command: the safety checks, the password mask and the stop
control all apply. Risky steps (send, delete, pay …) are asked in a Spacedive dialog on this Mac, so the person at the
Mac answers them, never the calling agent; no answer means no. SPACEDIVE_APPROVE=none refuses every risky step.

Protocol: JSON-RPC 2.0, one message per line on stdin/stdout. Everything the engine prints goes to stderr, so stdout
carries only protocol messages. One task at a time; status, stop, screenshot and controls answer while it runs.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Any, Callable, TextIO

NAME = "spacedive"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "Spacedive sees and works the Mac of the person who runs it. For anything with more than one step, give "
    "run_task the whole goal in the person's words; pass app to keep every step in one app. Use screenshot or "
    "controls to look before or after. Risky steps are asked on the Mac itself, and a no ends the task. Every "
    "result has ok; when ok is false, error says why and fix says what to do. Do not repeat the same call unchanged."
)
MAX_STEPS_CEILING = 200
SECONDS_CEILING = 86400

TOOLS: list[dict[str, Any]] = [
    {
        "name": "run_task",
        "title": "Run a task",
        "description": "Carry out a whole task on this Mac (clicks, typing, menus, shortcuts) and check each step. "
                       "Reports each step as progress. Cancel the call, or call stop, to stop it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "minLength": 1, "description": "The whole task in the person's words."},
                "app": {"type": "string", "minLength": 1,
                        "description": 'Keep every step in this app ("Notes"). It is brought to the front; steps that '
                                       "would switch to another app are refused. Leave out to work in the app in front."},
                "max_steps": {"type": "integer", "minimum": 1, "maximum": MAX_STEPS_CEILING,
                              "description": "Stop after this many actions. Default 40."},
                "max_seconds": {"type": "number", "minimum": 0, "maximum": SECONDS_CEILING,
                                "description": "Start no step after this many seconds. 0 = no limit. Default 900."},
                "dry_run": {"type": "boolean",
                            "description": "Plan the first step on the real screen and show where; click nothing."},
            },
            "required": ["goal"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True},
    },
    {
        "name": "screenshot",
        "title": "Screenshot of the front window",
        "description": "The front window as a JPEG, with password fields blacked out.",
        "inputSchema": {
            "type": "object",
            "properties": {"max_side": {"type": "integer", "minimum": 256, "maximum": 2560,
                                        "description": "Longest side of the image in pixels. Default 1280."}},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "controls",
        "title": "Controls of the front window",
        "description": "The front window's controls from the Accessibility tree: id, role, label, kind and frame. "
                       "Field values are left out. An empty list means the window shows no controls: use screenshot.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "status",
        "title": "Status",
        "description": "Version, whether a task is running and its steps so far, how the last task ended, and whether "
                       "Accessibility and Screen Recording are on for this server.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "stop",
        "title": "Stop the task",
        "description": "Stop the running task. Nothing stays pressed.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
]
_TOOL_NAMES = {t["name"] for t in TOOLS}


class BadArguments(ValueError):
    pass


# ------------------------------------------------------------------ the engine, behind small seams (tests swap them)


def _version() -> str:
    """The version of the code that runs (its pyproject.toml), like `spacedive status`; else the package's."""
    try:
        from spacedive import easyrun

        v = easyrun.version()
        if v and v != "?":
            return v
    except Exception:  # noqa: BLE001
        pass
    from spacedive import main

    return main._version()


def _run(goal: str, app: str, dry: bool) -> str:
    """One task through the same path as `spacedive "…"`: the reply line it would say."""
    from spacedive import main

    if app:
        return main.run_in_app(goal, dry)
    from spacedive.brain.brain import Brain
    from spacedive.voice.tts import Speaker

    said: list[str] = []
    main.REPLY_HOOKS.append(said.append)
    try:
        main.handle(Brain(), Speaker(enabled=False), goal, dry)
    finally:
        main.REPLY_HOOKS.remove(said.append)
    said = [s for s in said if s and s != "__stop__" and not s.startswith("ignored:")]
    return " ".join(said).strip() or "Done."


def _failed(reply: str) -> bool:
    from spacedive import main

    return main._failed(reply) or reply.startswith("Stopped") or reply in ("Gestoppt.",)


def _last_task() -> dict[str, Any]:
    from spacedive import main

    return dict(main.LAST_TASK)


def _step_hooks() -> list:
    from spacedive import main

    return main.STEP_HOOKS


def _stop() -> int:
    from spacedive import control

    return control.cancel_task()


def _capture(max_side: int) -> tuple[dict[str, Any], str | None]:
    """(facts, base64 JPEG or None). Password fields are blacked out by capture_front; it gives nothing while one
    cannot be hidden."""
    from spacedive.see import screen

    if not screen.capture_allowed():
        return {"ok": False, "error": "Screen Recording is off for the app that runs this server.",
                "fix": "Turn it on in System Settings › Privacy & Security › Screen Recording for your terminal or "
                       "agent app, then restart it. controls works without it."}, None
    frame = screen.capture_front()
    if frame is None:
        return {"ok": False, "error": "No picture: no window in front, or a password field that cannot be hidden.",
                "fix": "Bring a window to the front, or try again once the password field is closed."}, None
    w, h = frame.size
    data = screen.jpeg_b64(frame.image, max_side=max_side)
    return {"ok": True, "app": frame.app, "title": frame.title, "width": w, "height": h,
            "frame": {k: round(float(v)) for k, v in frame.bounds.items()}}, data


_DESKTOP: list[Any] = []


def _read_screen() -> dict[str, Any] | None:
    """The front window as the agent reads it (Accessibility only), or None without the permission."""
    from spacedive.act import actions

    if not actions.accessibility_ok():
        return None
    if not _DESKTOP:
        from spacedive.see.desktop import Desktop

        _DESKTOP.append(Desktop())  # its own reader: a running task keeps its node ids
    return _DESKTOP[0].observe(screenshot=False)


def _permissions() -> dict[str, bool]:
    from spacedive.act import actions
    from spacedive.see import screen

    try:
        ax = bool(actions.accessibility_ok())
    except Exception:  # noqa: BLE001
        ax = False
    try:
        rec = bool(screen.capture_allowed())
    except Exception:  # noqa: BLE001
        rec = False
    return {"accessibility": ax, "screen_recording": rec}


def controls_of(screen: dict[str, Any] | None) -> dict[str, Any]:
    """The tool's answer for one read screen: element rows only, values left out."""
    if screen is None:
        return {"ok": False, "error": "Accessibility is off for the app that runs this server.",
                "fix": "Turn it on in System Settings › Privacy & Security › Accessibility for your terminal or agent "
                       "app, then restart it.", "controls": []}
    rows = []
    for a in screen.get("actions") or []:
        if not str(a.get("id") or "").startswith("e"):
            continue  # scroll, wait, keys and other apps are the agent's own moves, not controls of the window
        label = str(a.get("label") or "")
        row: dict[str, Any] = {"id": a["id"], "role": str(a.get("role") or ""), "label": label.removesuffix(" (disabled)"),
                               "kind": str(a.get("kind") or "")}
        if label.endswith(" (disabled)"):
            row["enabled"] = False
        if a.get("focused"):
            row["focused"] = True
        rect = a.get("rect")
        if isinstance(rect, dict) and all(k in rect for k in ("x", "y", "w", "h")):
            row["frame"] = {k: round(float(rect[k])) for k in ("x", "y", "w", "h")}
        rows.append(row)
    out: dict[str, Any] = {"ok": True, "app": str(screen.get("app") or ""), "window": str(screen.get("title") or ""),
                           "controls": rows}
    if screen.get("dialog"):
        out["dialog"] = str(screen["dialog"])
    if not rows:
        out["note"] = "This window shows no controls to Accessibility. Use screenshot."
    return out


def install_broker() -> None:
    """Risky steps are asked in a dialog on this Mac: the person answers, never the agent that called. SPACEDIVE_APPROVE=all
    (approve everything) is not honoured here; SPACEDIVE_APPROVE=none refuses every risky step."""
    from spacedive import broker

    approver = broker.AutoApprover(False) if os.environ.get("SPACEDIVE_APPROVE") == "none" else broker.DialogApprover()
    broker.use(broker.Broker(approver, broker.default_audit_path(), policy=broker.default_policy()))


# ------------------------------------------------------------------ the server


class Server:
    def __init__(self, out: TextIO, *, run: Callable[[str, str, bool], str] = _run,
                 capture: Callable[[int], tuple[dict[str, Any], str | None]] = _capture,
                 read_screen: Callable[[], dict[str, Any] | None] = _read_screen,
                 stop: Callable[[], int] = _stop, version: Callable[[], str] = _version,
                 permissions: Callable[[], dict[str, bool]] = _permissions) -> None:
        self.out = out
        self.run, self.capture, self.read_screen, self.stop_task = run, capture, read_screen, stop
        self.version, self.permissions = version, permissions
        self._write = threading.Lock()
        self._busy = threading.Lock()  # held while a task runs: one task at a time
        self.task: dict[str, Any] | None = None  # the running task: id, goal, steps, started
        self.last: dict[str, Any] | None = None
        self.threads: list[threading.Thread] = []

    # ---- transport

    def send(self, msg: dict[str, Any]) -> None:
        line = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        with self._write:
            self.out.write(line + "\n")
            self.out.flush()

    def reply(self, mid: Any, result: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "id": mid, "result": result})

    def error(self, mid: Any, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})

    def serve(self, inp: TextIO) -> None:
        while True:
            line = inp.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.error(None, -32700, "Parse error")
                continue
            for one in msg if isinstance(msg, list) else [msg]:
                self.dispatch(one)
        # The client went away: stop what runs, so nothing goes on acting with nobody to see the result.
        if self.task is not None:
            self.stop_task()
        for t in self.threads:
            t.join(timeout=5)

    def dispatch(self, msg: Any) -> None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            if isinstance(msg, dict) and "method" not in msg:
                return  # a response to something we never asked: ignored
            self.error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
            return
        method, mid, params = msg["method"], msg.get("id"), msg.get("params") or {}
        notification = "id" not in msg
        if method == "notifications/cancelled":
            task = self.task
            if task is not None and isinstance(params, dict) and params.get("requestId") == task["id"]:
                self.stop_task()
            return
        if notification:
            return  # notifications/initialized and others need no answer
        if method == "initialize":
            asked = str((params or {}).get("protocolVersion") or "")
            self.reply(mid, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                             "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": NAME, "title": "Spacedive", "version": self.version()},
                             "instructions": INSTRUCTIONS})
        elif method == "ping":
            self.reply(mid, {})
        elif method == "tools/list":
            self.reply(mid, {"tools": TOOLS})
        elif method == "tools/call":
            name = (params or {}).get("name")
            if name not in _TOOL_NAMES:
                self.error(mid, -32602, f"Unknown tool: {name}")
                return
            args = (params or {}).get("arguments") or {}
            token = ((params or {}).get("_meta") or {}).get("progressToken")
            if name in ("status", "stop"):
                self.reply(mid, self.call(name, args, mid, token))  # answered at once, also while a task runs
                return
            t = threading.Thread(target=lambda: self.reply(mid, self.call(name, args, mid, token)), name=f"mcp-{name}",
                                 daemon=True)
            self.threads = [x for x in self.threads if x.is_alive()] + [t]
            t.start()
        else:
            self.error(mid, -32601, f"Method not found: {method}")

    # ---- tools

    def call(self, name: str, args: Any, mid: Any = None, token: Any = None) -> dict[str, Any]:
        try:
            if not isinstance(args, dict):
                raise BadArguments("arguments must be an object")
            data, image = getattr(self, "tool_" + name)(args, mid, token)
        except BadArguments as e:
            data, image = {"ok": False, "error": str(e), "fix": "Fix the arguments and call again."}, None
        except Exception as e:  # noqa: BLE001  (a tool that fails says why; the server keeps running)
            print(f"  ! mcp {name}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            data, image = {"ok": False, "error": f"{type(e).__name__}: {e}"}, None
        content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
        if image:
            content.append({"type": "image", "data": image, "mimeType": "image/jpeg"})
        return {"content": content, "structuredContent": data, "isError": not data.get("ok", False)}

    def tool_run_task(self, args: dict[str, Any], mid: Any, token: Any) -> tuple[dict[str, Any], None]:
        goal, app, steps, seconds, dry = _task_args(args)
        if not self._busy.acquire(blocking=False):
            running = self.task or {}
            return {"ok": False, "error": f"A task is already running: {running.get('goal', '')}",
                    "fix": "Wait for it to end (status), or call stop."}, None
        started = time.monotonic()
        self.task = task = {"id": mid, "goal": goal, "app": app, "steps": [], "started": started}

        def on_step(line: str, _step: dict) -> None:
            task["steps"].append(line)
            if token is not None:
                self.send({"jsonrpc": "2.0", "method": "notifications/progress",
                           "params": {"progressToken": token, "progress": len(task["steps"]), "message": line}})

        hooks = _step_hooks()
        env = {"SPACEDIVE_MAX_STEPS": str(steps) if steps else None,
               "SPACEDIVE_MAX_SECONDS": f"{seconds:g}" if seconds is not None else None,
               "SPACEDIVE_TASK_APP": app or None}
        before = {k: os.environ.get(k) for k in env}
        try:
            for k, v in env.items():  # this task's limits; the process's own settings come back afterwards
                if v is not None:
                    os.environ[k] = v
                elif k == "SPACEDIVE_TASK_APP":
                    os.environ.pop(k, None)  # no app named: the app in front, whatever an earlier call said
            hooks.append(on_step)
            from spacedive import main

            main.LAST_TASK.clear()
            reply = str(self.run(goal, app, dry) or "")
        finally:
            if on_step in hooks:
                hooks.remove(on_step)
            for k, v in before.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            self.task = None
            self._busy.release()
        last = _last_task()
        ok = not _failed(reply)
        out: dict[str, Any] = {"ok": ok, "summary": reply, "steps": list(task["steps"]),
                               "status": last.get("status") or ("done" if ok else "stopped"),
                               "seconds": round(time.monotonic() - started, 1)}
        if app:
            out["app"] = app
        if not ok:
            out["error"] = last.get("error") or reply
            out["fix"] = _fix(reply + " " + str(last.get("error") or ""))
        self.last = {"goal": goal, "ok": ok, "summary": reply, "status": out["status"]}
        return out, None

    def tool_screenshot(self, args: dict[str, Any], _mid: Any, _token: Any) -> tuple[dict[str, Any], str | None]:
        side = args.get("max_side", 1280)
        if isinstance(side, bool) or not isinstance(side, int) or not 256 <= side <= 2560:
            raise BadArguments("max_side takes a whole number from 256 to 2560")
        return self.capture(side)

    def tool_controls(self, _args: dict[str, Any], _mid: Any, _token: Any) -> tuple[dict[str, Any], None]:
        return controls_of(self.read_screen()), None

    def tool_status(self, _args: dict[str, Any], _mid: Any, _token: Any) -> tuple[dict[str, Any], None]:
        task = self.task
        out: dict[str, Any] = {"ok": True, "version": self.version(), "running": task is not None, **self.permissions()}
        if task is not None:
            out["task"] = {"goal": task["goal"], "steps": list(task["steps"]),
                           "seconds": round(time.monotonic() - task["started"], 1), **({"app": task["app"]} if task["app"] else {})}
        if self.last is not None:
            out["last"] = dict(self.last)
        return out, None

    def tool_stop(self, _args: dict[str, Any], _mid: Any, _token: Any) -> tuple[dict[str, Any], None]:
        running = self.task is not None
        self.stop_task()
        return {"ok": True, "stopped": running, "summary": "Stopping the task." if running else "No task was running."}, None


def _task_args(args: dict[str, Any]) -> tuple[str, str, int | None, float | None, bool]:
    extra = set(args) - {"goal", "app", "max_steps", "max_seconds", "dry_run"}
    if extra:
        raise BadArguments(f"unknown argument: {', '.join(sorted(extra))}")
    goal = args.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise BadArguments("goal is required: the whole task in words")
    app = args.get("app")
    if app is not None and (not isinstance(app, str) or not app.strip()):
        raise BadArguments("app must be an app name, or left out")
    steps = args.get("max_steps")
    if steps is not None and (isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= MAX_STEPS_CEILING):
        raise BadArguments(f"max_steps takes a whole number from 1 to {MAX_STEPS_CEILING}")
    seconds = args.get("max_seconds")
    if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                                or not 0 <= seconds <= SECONDS_CEILING):
        raise BadArguments(f"max_seconds takes a number from 0 (no limit) to {SECONDS_CEILING}")
    dry = args.get("dry_run", False)
    if not isinstance(dry, bool):
        raise BadArguments("dry_run is true or false")
    return " ".join(goal.split()), " ".join((app or "").split()), steps, float(seconds) if seconds is not None else None, dry


def _fix(text: str) -> str:
    t = text.lower()
    if "not approved" in t or "said no" in t:
        return "The person said no on the Mac (or did not answer). Ask them before trying again."
    if "limit" in t or "budget" in t:
        return "Split the task into smaller ones, or raise max_steps / max_seconds."
    if "stays in" in t or "come to the front" in t or "coming to the front" in t:
        return "Check the app name, or leave app out when the task needs more than one app."
    if "stopped" in t or "gestoppt" in t or "took over" in t:
        return "The task was stopped on the Mac. Ask the person before starting it again."
    return "Look with screenshot or controls, then give a more exact goal."


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[2:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if argv:
        print(f"spacedive mcp takes no arguments (got {' '.join(argv)}). See: spacedive mcp --help", file=sys.stderr)
        return 2
    # stdout carries protocol messages only: the engine's prints (and any child process's) go to stderr.
    proto = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    install_broker()
    print(f"Spacedive MCP server {_version()} on stdio", file=sys.stderr, flush=True)
    Server(proto).serve(sys.stdin)
    return 0


if __name__ == "__main__":
    sys.exit(main())
