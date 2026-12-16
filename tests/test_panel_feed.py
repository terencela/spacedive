"""The menu-bar panel's task feed (spacedive/pointer/feed.py), its wiring through the buddy, main and the agent, the
panel's events back (mode, talk, Jobs, Quit), and the onboarding commands in spacedive/settings.py. Nothing is drawn: the
buddy process is faked; the Swift side has its own checks (apps/mac/scripts/snap-ui.sh)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from spacedive.pointer import buddy as buddy_mod
from spacedive.pointer import feed

ROOT = Path(__file__).resolve().parents[1]


class Rec:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def __call__(self, **msg) -> bool:
        self.sent.append(msg)
        return True

    def cmds(self) -> list[str]:
        return [m["cmd"] for m in self.sent]


# ---------------------------------------------------------------- labels


@pytest.mark.parametrize("action, op, text, want", [
    ({"label": "Send"}, "CLICK", None, "Clicked Send"),
    ({"label": "Search"}, "TYPE_TEXT", "Spacedive", "Typed “Spacedive” into Search"),
    ({"label": "Notes"}, "OPEN_APP", None, "Opened Notes"),
    ({"label": "return", "key": "return"}, "PRESS_KEY", None, "Pressed return"),
    ({"label": "the card"}, "DRAG", None, "Dragged the card"),
    ({"label": "Export…"}, "MENU", None, "Chose Export…"),
    ({"label": "Play"}, "LOOK", None, "Clicked Play"),
    (None, "WAIT", None, "Waited for the screen"),
])
def test_done_labels_are_plain_past_tense_sentences(action, op, text, want):
    assert feed.done_label(action, op, text) == want


def test_long_typed_text_is_shortened():
    s = feed.done_label({"label": ""}, "TYPE_TEXT", "x" * 200)
    assert s.startswith("Typed “") and s.endswith("…”") and len(s) < 70


def test_plan_labels_are_instructions():
    assert feed.plan_label({"op": "CLICK", "action": {"label": "Search"}}) == "Click Search"
    assert feed.plan_label({"op": "TYPE_TEXT", "text": "Spacedive", "action": {"label": "Name"}}) == "Type “Spacedive” into Name"
    assert feed.plan_label({"op": "DONE"}) == "Check it is done"


# ---------------------------------------------------------------- the feed


def test_a_task_runs_heard_then_steps_then_end(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "background")
    r = Rec()
    f = feed.TaskFeed(r)
    tid = f.task_start("search for Spacedive")
    assert r.cmds() == ["task_start", "step_done", "step_start"]
    start = r.sent[0]
    assert start["id"] == tid and start["title"] == "search for Spacedive" and start["mode"] == "background"
    assert r.sent[1]["label"] == "Heard “search for Spacedive”"
    assert r.sent[2] == {"cmd": "step_start", "id": tid, "label": "Reading the screen", "placeholder": True}

    f.step({"action": {"label": "the search field"}, "operation": "CLICK", "text": None, "step": 1})
    done = r.sent[3]
    assert done["cmd"] == "step_done" and done["label"] == "Clicked the search field" and done["id"] == tid
    assert isinstance(done["ms"], int) and done["ms"] >= 0
    assert r.sent[4]["cmd"] == "step_start" and r.sent[4]["placeholder"] is True

    f.plan([{"op": "CLICK", "action": {"label": "Search"}}, {"op": "DONE"}])
    assert r.sent[5] == {"cmd": "step_plan", "id": tid, "items": ["Click Search", "Check it is done"]}

    f.step({"action": None, "operation": "DONE", "text": None, "step": 2})  # the end is said by task_end
    assert len(r.sent) == 6

    assert f.task_end("done", "Done.")
    assert r.sent[-1] == {"cmd": "task_end", "id": tid, "status": "done", "text": "Done."}
    assert f.id is None and not f.task_end("done") and not f.step_done("x") and not f.plan([])


def test_typed_tasks_say_typed_once():
    r = Rec()
    f = feed.TaskFeed(r)
    f.typed()
    f.task_start("open notes")
    assert r.sent[1]["label"] == "Typed “open notes”"
    f.task_end("done")
    f.task_start("open mail")
    assert r.sent[-2]["label"].startswith("Heard")


def test_a_new_task_closes_one_left_open():
    r = Rec()
    f = feed.TaskFeed(r)
    first = f.task_start("a")
    f.task_start("b")
    ends = [m for m in r.sent if m["cmd"] == "task_end"]
    assert ends == [{"cmd": "task_end", "id": first, "status": "stopped", "text": ""}]


def test_the_feed_never_raises():
    def boom(**_):
        raise BrokenPipeError

    f = feed.TaskFeed(boom)
    f.task_start("x")
    assert f.step_done("y") is False and f.task_end("done") is False


@pytest.mark.parametrize("reply, failed, want", [
    ("Done.", False, "done"),
    ("I couldn't finish that.", True, "failed"),
    ("Stopped.", False, "stopped"),
    ("Gestoppt.", False, "stopped"),
    ("You took over.", False, "stopped"),
    ("__stop__", False, "stopped"),
    ("ignored: shortcut idle", False, "ignored"),
    ("", False, "ignored"),
    ("[dry] would click Send", False, "dry_run"),
    ("Dry run: already done, nothing to do.", False, "dry_run"),
    ("I think it's done. Please check.", False, "unverified"),
])
def test_end_status_from_the_reply(reply, failed, want):
    assert feed.status_for(reply, failed) == want


def test_talk_key_labels():
    assert feed.talk_key_label("section") == "§"
    assert feed.talk_key_label("right_option") == "Right ⌥"
    assert feed.talk_key_label("key:100") == "F8"
    assert feed.talk_key_label("key:49:524288") == "⌥Space"


# ---------------------------------------------------------------- through the buddy


class _Alive:
    def poll(self):
        return None


def _fake_buddy(monkeypatch) -> tuple[buddy_mod.Buddy, Rec]:
    b = buddy_mod.Buddy(exe=Path("/nonexistent"))
    r = Rec()
    monkeypatch.setattr(b, "send", r)
    b.proc = _Alive()  # type: ignore[assignment]
    return b, r


def test_begin_and_finish_frame_a_task(monkeypatch):
    b, r = _fake_buddy(monkeypatch)
    b.begin("open notes")
    assert r.cmds()[:3] == ["task_start", "step_done", "step_start"] and "working" in r.cmds()
    b.step({"action": {"label": "Notes"}, "operation": "OPEN_APP", "text": None, "step": 1})
    assert any(m.get("label") == "Opened Notes" for m in r.sent)
    b.finish("Done.")
    end = [m for m in r.sent if m["cmd"] == "task_end"]
    assert len(end) == 1 and end[0]["status"] == "done"


def test_finish_after_a_takeover_is_stopped(monkeypatch):
    b, r = _fake_buddy(monkeypatch)
    b.begin("send it")
    b._paused_at = __import__("time").monotonic()
    b.finish("Done.")
    assert [m for m in r.sent if m["cmd"] == "task_end"][0]["status"] == "stopped"


def test_feed_never_starts_a_buddy(monkeypatch):
    b = buddy_mod.Buddy(exe=Path("/nonexistent"))
    r = Rec()
    monkeypatch.setattr(b, "send", r)
    b.feed.task_start("x")  # no process: nothing is sent, nothing is started
    assert r.sent == []


def test_a_typed_event_marks_the_next_task_typed(monkeypatch):
    b, r = _fake_buddy(monkeypatch)
    b.dispatch(json.dumps({"event": "typed", "text": "open notes"}))
    b.begin("open notes")
    assert r.sent[1]["label"].startswith("Typed")


def test_panel_state_carries_mode_talk_key_and_model(monkeypatch):
    b, r = _fake_buddy(monkeypatch)
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "dry_run")
    monkeypatch.setattr(feed, "talk_key_label", lambda value=None: "§")
    monkeypatch.setattr(feed, "model_label", lambda: "OpenRouter")
    monkeypatch.setattr(feed, "talk_combo_label", lambda value=None, prefs=None: "⌃Space")
    assert b.panel_state()
    sent = r.sent[-1]
    assert {k: sent[k] for k in ("cmd", "mode", "talk_key", "model", "talk_combo")} == {
        "cmd": "panel_state", "mode": "dry_run", "talk_key": "§", "model": "OpenRouter", "talk_combo": "⌃Space"}
    assert sent["paused"] is False  # pause everything is off (spacedive/safety.py)


def test_wait_hello_reads_the_caps():
    b = buddy_mod.Buddy(exe=Path("/nonexistent"))
    assert not b.wait_hello(0.01)
    b.dispatch(json.dumps({"event": "hello", "caps": ["panel", "feed", "onboarding"]}))
    assert b.wait_hello(0.01) and {"panel", "feed", "onboarding"} <= b.caps


# ---------------------------------------------------------------- the panel's events


def test_mode_switch_applies_now_and_is_saved(monkeypatch):
    from spacedive import settings

    saved = []
    monkeypatch.setattr(settings, "set_value", lambda n, v: saved.append((n, v)) or {"ok": True})
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    buddy_mod._on_event({"event": "mode", "mode": "background"})
    assert os.environ["SPACEDIVE_RUN_MODE"] == "background" and saved == [("mode", "background")]
    from spacedive.act import run_mode

    assert run_mode.background()
    assert buddy_mod.set_mode("nonsense") == "" and saved == [("mode", "background")]


def test_jobs_and_quit_from_the_panel(monkeypatch):
    from spacedive import control

    shown, quit_ = [], []
    monkeypatch.setattr(control, "quit_now", lambda code=0: quit_.append(code))
    buddy_mod._on_event({"event": "quit"})
    import time

    for _ in range(50):
        if quit_:
            break
        time.sleep(0.01)
    assert quit_ == [0]


def test_main_feeds_the_panel_from_agent_steps(monkeypatch):
    from spacedive import main

    calls = []

    class FakeFeed:
        def step(self, s):
            calls.append(("step", s))

        def plan(self, s):
            calls.append(("plan", s))

    class FakeBuddy:
        available = True
        feed = FakeFeed()

    monkeypatch.setattr(buddy_mod, "get", lambda: FakeBuddy())
    main._buddy_feed("step", {"operation": "CLICK"})
    main._buddy_feed("plan", [])
    main._buddy_feed("nope")  # unknown: swallowed
    assert calls == [("step", {"operation": "CLICK"}), ("plan", [])]


def test_main_wires_steps_plans_talk_and_the_panel():
    s = (ROOT / "spacedive/main.py").read_text()
    assert '_buddy_feed("step", step)' in s and 'agent_cm.on_plan = lambda steps: _buddy_feed("plan", steps)' in s
    assert "_b.handlers.append(on_panel_talk)" in s
    assert "show_item=not panel" in s and "_start_panel()" in s


def test_start_panel_opens_onboarding_once(monkeypatch, tmp_path):
    from spacedive import main, settings

    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path))
    monkeypatch.delenv("SPACEDIVE_ONBOARDING", raising=False)
    sent = []

    class FakeBuddy:
        available = True
        caps = {"panel", "onboarding"}

        def panel_state(self):
            return True

        def wait_hello(self, t):
            return True

        def send(self, **m):
            sent.append(m)
            return True

    monkeypatch.setattr(buddy_mod, "get", lambda: FakeBuddy())
    assert main._start_panel() is True and sent == [{"cmd": "onboarding"}]
    settings.mark_onboarded()
    sent.clear()
    assert main._start_panel() is True and sent == []


def test_start_panel_without_a_panel_buddy_keeps_the_python_menu(monkeypatch):
    from spacedive import main

    class Old:
        available = True
        caps: set = set()

        def panel_state(self):
            return True

        def wait_hello(self, t):
            return False

    monkeypatch.setattr(buddy_mod, "get", lambda: Old())
    assert main._start_panel() is False


def test_menubar_can_leave_its_item_out():
    from spacedive.voice.menubar import MenuBar

    m = MenuBar(on_stop=lambda: None, on_quit=lambda: None, show_item=False)
    assert m.show_item is False and MenuBar(on_stop=lambda: None, on_quit=lambda: None).show_item is True


# ---------------------------------------------------------------- the agent's plan hook


def test_agent_reports_the_steps_left_in_its_plan():
    from spacedive.act.agent import Agent

    a = Agent.__new__(Agent)
    seen = []
    a.on_plan = seen.append
    a.state = {}
    a.plan = {"steps": [{"op": "CLICK", "action": {"label": "Search"}}], "pid": 1, "title": "t", "reason": "r"}
    a._notify_plan()
    a._drop_plan("element gone")
    assert seen == [[{"op": "CLICK", "action": {"label": "Search"}}], []]
    a.on_plan = lambda s: (_ for _ in ()).throw(RuntimeError("panel gone"))
    a.plan = {"steps": []}
    a._notify_plan()  # feedback only: never breaks the task


# ---------------------------------------------------------------- settings: provider, onboarding


def test_provider_setting_round_trip(monkeypatch, tmp_path):
    from spacedive import settings

    env = tmp_path / ".env"
    monkeypatch.setenv("SPACEDIVE_SETTINGS_FILE", str(env))
    assert settings.current()["provider"] == "auto"
    settings.set_value("provider", "chatgpt")
    assert "SPACEDIVE_PROVIDER=chatgpt" in env.read_text() and settings.current()["provider"] == "chatgpt"
    settings.set_value("provider", "auto")
    assert "SPACEDIVE_PROVIDER" not in env.read_text()
    with pytest.raises(ValueError):
        settings.set_value("provider", "anthropic")


def test_onboarded_mark_and_cli(monkeypatch, tmp_path, capsys):
    from spacedive import settings
    from spacedive.brain import providers

    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path))
    assert not settings.onboarded()
    assert settings.main(["onboarded"]) == 0 and settings.onboarded()
    assert json.loads(capsys.readouterr().out.strip())["ok"] is True
    monkeypatch.setattr(providers, "describe", lambda: [{"id": "chatgpt", "status": "ok"}])
    assert settings.main(["providers", "--json"]) == 0
    assert json.loads(capsys.readouterr().out.strip()) == {"providers": [{"id": "chatgpt", "status": "ok"}]}


def test_onboarding_command_starts_the_buddy_window(monkeypatch, tmp_path):
    from spacedive import settings

    exe = tmp_path / "spacedive-buddy"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    started = []
    monkeypatch.setattr(settings, "buddy_exe", lambda: exe)
    monkeypatch.setattr(settings.subprocess, "Popen", lambda args, **kw: started.append(args))
    assert settings.main(["onboarding"]) == 0 and started == [[str(exe), "--onboarding"]]
    s = (ROOT / "spacedive/main.py").read_text()
    assert 'sys.argv[1:2] == ["onboarding"]' in s
    assert "spacedive onboarding" in (ROOT / "apps/mac/scripts/spacedive").read_text()


# ---------------------------------------------------------------- the Swift side speaks the same protocol


def test_swift_panel_handles_every_feed_message():
    panel = (ROOT / "apps/mac/buddy/Panel.swift").read_text()
    for cmd in ("task_start", "step_start", "step_done", "step_plan", "task_end", "panel_state"):
        assert f'case "{cmd}"' in panel
    for ev in ('"typed"', '"talk"', '"mode"', '"stop"', '"open_settings"', '"quit"'):
        assert ev in panel
    main_swift = (ROOT / "apps/mac/buddy/main.swift").read_text()
    assert "panelObserve(cmd, msg)" in main_swift and '"panel"' in main_swift and '--onboarding' in main_swift


def test_onboarding_reads_permissions_without_prompting():
    s = (ROOT / "apps/mac/buddy/Onboarding.swift").read_text()
    for probe in ("AXIsProcessTrusted()", "CGPreflightListenEventAccess()", "CGPreflightScreenCaptureAccess()",
                  "AVCaptureDevice.authorizationStatus(for: .audio)"):
        assert probe in s
    for prompt in ("AXIsProcessTrustedWithOptions", "CGRequestListenEventAccess", "CGRequestScreenCaptureAccess",
                   "requestAccess(for"):
        assert prompt not in s
