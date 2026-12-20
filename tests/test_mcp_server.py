"""`spacedive mcp`: a stdio MCP server other agents use (spacedive/mcp_server.py). Tools run_task (goal, app, max_steps,
max_seconds, dry_run), screenshot, controls, status and stop. Nothing here drives a real app: the engine is faked
behind the server's seams, and the one subprocess test only lists tools."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from spacedive import broker, main, mcp_server


class Out(io.StringIO):
    def messages(self) -> list[dict]:
        return [json.loads(x) for x in self.getvalue().splitlines() if x.strip()]


def _server(**kw) -> tuple[mcp_server.Server, Out]:
    out = Out()
    kw.setdefault("version", lambda: "9.9.9")
    kw.setdefault("permissions", lambda: {"accessibility": True, "screen_recording": False})
    kw.setdefault("stop", lambda: 0)
    return mcp_server.Server(out, **kw), out


def _call(s: mcp_server.Server, name: str, args: dict | None = None, token=None, mid=1) -> dict:
    return s.call(name, args or {}, mid, token)


# ------------------------------------------------------------------ protocol


def test_initialize_and_list_tools():
    s, out = _server()
    s.dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    s.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"})
    s.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    s.dispatch({"jsonrpc": "2.0", "id": 3, "method": "ping"})
    s.dispatch({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    first, tools, ping, unknown = out.messages()
    assert first["result"]["protocolVersion"] == "2025-03-26"
    assert first["result"]["serverInfo"] == {"name": "spacedive", "title": "Spacedive", "version": "9.9.9"}
    assert "tools" in first["result"]["capabilities"]
    names = {t["name"] for t in tools["result"]["tools"]}
    assert {"run_task", "screenshot", "controls", "status", "stop"} <= names
    assert ping == {"jsonrpc": "2.0", "id": 3, "result": {}}
    assert unknown["error"]["code"] == -32601


def test_an_unknown_protocol_version_gets_ours():
    s, out = _server()
    s.dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
    assert out.messages()[0]["result"]["protocolVersion"] == mcp_server.PROTOCOLS[0]


def test_run_task_schema():
    run = next(t for t in mcp_server.TOOLS if t["name"] == "run_task")["inputSchema"]
    assert run["required"] == ["goal"]
    p = run["properties"]
    assert p["max_steps"]["minimum"] == 1 and p["max_steps"]["maximum"] == 200
    assert p["max_seconds"]["minimum"] == 0
    assert p["app"]["type"] == "string" and p["dry_run"]["type"] == "boolean"


def test_bad_json_and_unknown_tool():
    s, out = _server()
    s.serve(io.StringIO("not json\n" + json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                                    "params": {"name": "format_disk", "arguments": {}}}) + "\n"))
    parse, unknown = out.messages()
    assert parse["error"]["code"] == -32700
    assert unknown["id"] == 5 and unknown["error"]["code"] == -32602


# ------------------------------------------------------------------ run_task


def test_run_task_carries_the_limits_and_restores_them(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_MAX_STEPS", "12")
    monkeypatch.delenv("SPACEDIVE_MAX_SECONDS", raising=False)
    monkeypatch.delenv("SPACEDIVE_TASK_APP", raising=False)
    seen = {}

    def run(goal, app, dry):
        from spacedive.act import agent, task_scope

        seen.update(goal=goal, app=app, dry=dry, steps=agent.step_budget(), seconds=task_scope.time_budget(),
                    scope=task_scope.app_scope())
        return "Done."

    s, _ = _server(run=run)
    res = _call(s, "run_task", {"goal": "add  milk", "app": "Notes", "max_steps": 5, "max_seconds": 30, "dry_run": True})
    assert seen == {"goal": "add milk", "app": "Notes", "dry": True, "steps": 5, "seconds": 30, "scope": "Notes"}
    assert res["isError"] is False and res["structuredContent"]["ok"] and res["structuredContent"]["app"] == "Notes"
    assert os.environ["SPACEDIVE_MAX_STEPS"] == "12"
    assert "SPACEDIVE_MAX_SECONDS" not in os.environ and "SPACEDIVE_TASK_APP" not in os.environ


def test_run_task_without_limits_keeps_the_settings(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_MAX_STEPS", "12")
    monkeypatch.setenv("SPACEDIVE_TASK_APP", "Mail")  # left from an earlier call: a call without app is unscoped
    seen = {}

    def run(goal, app, dry):
        from spacedive.act import agent, task_scope

        seen.update(steps=agent.step_budget(), scope=task_scope.app_scope())
        return "Done."

    s, _ = _server(run=run)
    _call(s, "run_task", {"goal": "open Notes"})
    assert seen == {"steps": 12, "scope": ""}


@pytest.mark.parametrize("args", [
    {}, {"goal": " "}, {"goal": 3}, {"goal": "x", "max_steps": 0}, {"goal": "x", "max_steps": 201},
    {"goal": "x", "max_steps": True}, {"goal": "x", "max_steps": 2.5}, {"goal": "x", "max_seconds": -1},
    {"goal": "x", "max_seconds": "10"}, {"goal": "x", "app": ""}, {"goal": "x", "dry_run": "yes"},
    {"goal": "x", "confirm": True},
])
def test_bad_arguments_run_nothing(args):
    s, _ = _server(run=lambda *a: pytest.fail("must not run"))
    res = _call(s, "run_task", args)
    assert res["isError"] and not res["structuredContent"]["ok"] and res["structuredContent"]["fix"]


def test_each_step_is_reported_as_progress():
    def run(goal, app, dry):
        for i, line in enumerate(["Click New Note", "Type “milk”"], 1):
            for hook in list(main.STEP_HOOKS):
                hook(line, {"step": i})
        return "Done."

    s, out = _server(run=run)
    res = _call(s, "run_task", {"goal": "add milk"}, token="tok-1")
    assert res["structuredContent"]["steps"] == ["Click New Note", "Type “milk”"]
    progress = [m["params"] for m in out.messages() if m.get("method") == "notifications/progress"]
    assert progress == [{"progressToken": "tok-1", "progress": 1, "message": "Click New Note"},
                        {"progressToken": "tok-1", "progress": 2, "message": "Type “milk”"}]
    assert main.STEP_HOOKS == []  # the listener is gone after the task


def test_a_failed_task_says_why_and_what_to_do(monkeypatch):
    def run(goal, app, dry):
        main.LAST_TASK.update(status="blocked", steps=1, error="Not approved: Send")
        return "I couldn't finish that."

    s, _ = _server(run=run)
    res = _call(s, "run_task", {"goal": "send the mail"})
    data = res["structuredContent"]
    assert res["isError"] and data["status"] == "blocked" and data["error"] == "Not approved: Send"
    assert "said no" in data["fix"]


def test_one_task_at_a_time_and_status_stop_answer_while_it_runs():
    gate, started = threading.Event(), threading.Event()
    stops = []

    def run(goal, app, dry):
        for hook in list(main.STEP_HOOKS):
            hook("Click New Note", {"step": 1})
        started.set()
        gate.wait(5)
        return "Stopped."

    s, out = _server(run=run, stop=lambda: stops.append(1) or 1)
    s.dispatch({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                "params": {"name": "run_task", "arguments": {"goal": "a long task", "app": "Notes"}}})
    assert started.wait(5)
    busy = _call(s, "run_task", {"goal": "another"})
    assert busy["isError"] and "already running: a long task" in busy["structuredContent"]["error"]
    st = _call(s, "status")["structuredContent"]
    assert st["running"] and st["task"]["goal"] == "a long task" and st["task"]["app"] == "Notes"
    assert st["task"]["steps"] == ["Click New Note"]
    stopped = _call(s, "stop")["structuredContent"]
    assert stopped == {"ok": True, "stopped": True, "summary": "Stopping the task."}
    s.dispatch({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 10}})
    s.dispatch({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}})  # not ours
    assert stops == [1, 1]
    gate.set()
    for t in s.threads:
        t.join(5)
    done = next(m for m in out.messages() if m.get("id") == 10)
    assert done["result"]["isError"] and done["result"]["structuredContent"]["status"] == "stopped"
    after = _call(s, "status")["structuredContent"]
    assert not after["running"] and after["last"]["goal"] == "a long task" and after["last"]["ok"] is False


def test_the_client_leaving_stops_the_task():
    gate, started, stops = threading.Event(), threading.Event(), []

    def run(goal, app, dry):
        started.set()
        gate.wait(5)
        return "Stopped."

    s, _ = _server(run=run, stop=lambda: (stops.append(1), gate.set()) and 1)
    msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "run_task", "arguments": {"goal": "x"}}})

    class Slow(io.StringIO):
        def readline(self, *a):
            line = super().readline(*a)
            if not line:
                started.wait(5)
            return line

    s.serve(Slow(msg + "\n"))
    assert stops == [1]


def test_status_without_a_task():
    s, _ = _server()
    st = _call(s, "status")["structuredContent"]
    assert st == {"ok": True, "version": "9.9.9", "running": False, "accessibility": True, "screen_recording": False}


# ------------------------------------------------------------------ the real paths behind the seams


def test_the_default_runner_goes_through_the_normal_command_path(monkeypatch):
    seen = {}

    def handle(brain, speaker, utterance, dry, **k):
        seen.update(utterance=utterance, dry=dry, speaking=speaker.enabled)
        main.deliver(speaker, utterance, "Opened Notes.", dry=True)
        return True

    monkeypatch.setattr(main, "handle", handle)
    assert mcp_server._run("open Notes", "", False) == "Opened Notes."
    assert seen == {"utterance": "open Notes", "dry": False, "speaking": False}
    assert main.REPLY_HOOKS == []


def test_the_default_runner_keeps_a_scoped_task_in_its_app(monkeypatch):
    monkeypatch.setattr(main, "run_in_app", lambda goal, dry: f"in app: {goal} {dry}")
    monkeypatch.setattr(main, "handle", lambda *a, **k: pytest.fail("no router for a scoped task"))
    assert mcp_server._run("add milk", "Notes", True) == "in app: add milk True"


def test_risky_steps_are_asked_on_the_mac_never_auto_approved(monkeypatch):
    prev = broker._BROKER
    try:
        monkeypatch.setenv("SPACEDIVE_APPROVE", "all")
        mcp_server.install_broker()
        assert isinstance(broker.get().approver, broker.DialogApprover)
        monkeypatch.setenv("SPACEDIVE_APPROVE", "none")
        mcp_server.install_broker()
        b = broker.get()
        assert isinstance(b.approver, broker.AutoApprover) and b.approver.answer is False
    finally:
        broker._BROKER = prev


# ------------------------------------------------------------------ screenshot and controls


def test_screenshot_returns_the_picture():
    s, _ = _server(capture=lambda side: ({"ok": True, "app": "Notes", "title": "Doc", "width": 800, "height": 600}, "QUJD"))
    res = _call(s, "screenshot", {"max_side": 1024})
    assert not res["isError"]
    assert {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"} in res["content"]
    assert json.loads(res["content"][0]["text"])["app"] == "Notes"


@pytest.mark.parametrize("side", [0, 100, 5000, "big", True])
def test_screenshot_checks_its_size(side):
    s, _ = _server(capture=lambda side: pytest.fail("no capture"))
    assert _call(s, "screenshot", {"max_side": side})["isError"]


def test_screenshot_without_permission_says_how():
    # tests never capture (SPACEDIVE_NO_CAPTURE): the real capture path answers with the fix, never a prompt
    data, image = mcp_server._capture(1280)
    assert image is None and not data["ok"] and "Screen Recording" in data["fix"]


def test_controls_lists_elements_without_values():
    screen = {"app": "Mail", "title": "Inbox", "dialog": "Save changes?", "actions": [
        {"id": "e1", "node": 1, "kind": "click", "role": "button", "label": "Send", "rect": {"x": 1.4, "y": 2, "w": 30, "h": 20}},
        {"id": "e2", "node": 2, "kind": "fill", "role": "textfield", "label": "To", "value": "anna@example.com",
         "current_value": "anna@example.com", "focused": True},
        {"id": "e3", "node": 3, "kind": "click", "role": "button", "label": "Archive (disabled)"},
        {"id": "scroll_down", "kind": "scroll", "label": "Scroll down"},
        {"id": "key:enter", "kind": "key", "label": "press enter"},
        {"id": "app:Safari", "kind": "open_app", "label": "Safari"}]}
    s, _ = _server(read_screen=lambda: screen)
    data = _call(s, "controls")["structuredContent"]
    assert data["app"] == "Mail" and data["window"] == "Inbox" and data["dialog"] == "Save changes?"
    assert data["controls"] == [
        {"id": "e1", "role": "button", "label": "Send", "kind": "click", "frame": {"x": 1, "y": 2, "w": 30, "h": 20}},
        {"id": "e2", "role": "textfield", "label": "To", "kind": "fill", "focused": True},
        {"id": "e3", "role": "button", "label": "Archive", "kind": "click", "enabled": False}]
    assert "anna@example.com" not in json.dumps(data)


def test_controls_empty_window_and_no_permission():
    assert mcp_server.controls_of({"app": "Game", "actions": []})["note"].endswith("Use screenshot.")
    off = mcp_server.controls_of(None)
    assert not off["ok"] and "Accessibility" in off["fix"]


# ------------------------------------------------------------------ the command


def test_stdout_carries_only_protocol_messages():
    root = Path(__file__).resolve().parents[1]
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "run_task", "arguments": {"goal": ""}}}]
    env = {**os.environ, "SPACEDIVE_NO_CAPTURE": "1", "PYTHONPATH": str(root)}
    p = subprocess.run([sys.executable, "-m", "spacedive.main", "mcp"], input="".join(json.dumps(m) + "\n" for m in msgs),
                       capture_output=True, text=True, timeout=120, cwd=root, env=env)
    assert p.returncode == 0, p.stderr[-2000:]
    lines = [json.loads(x) for x in p.stdout.splitlines()]
    assert [m.get("id") for m in lines] == [1, 2, 3]
    assert lines[2]["result"]["isError"]
    assert "MCP server" in p.stderr


def test_the_command_takes_no_arguments(capsys):
    assert mcp_server.main(["--http", "8080"]) == 2
    assert mcp_server.main(["--help"]) == 0
    assert "spacedive mcp" in capsys.readouterr().out


def test_the_version_is_the_running_code():
    import tomllib

    want = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]["version"]
    assert mcp_server._version() == want
