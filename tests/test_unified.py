import json
import sys
import sys
from pathlib import Path

import httpx
import pytest

from spacedive import broker, packs, pointer, routes
from spacedive.act import tools
from spacedive.routes import browser

ROOT = Path(__file__).resolve().parents[1]
SCREEN = {"app": "Safari", "actions": [
    {"id": "e1", "kind": "click", "label": "Teilen", "rect": {"x": 100, "y": 50, "w": 40, "h": 20}},
    {"id": "e2", "kind": "fill", "label": "Suche", "rect": {"x": 300, "y": 50, "w": 200, "h": 24}},
]}


# ---------------------------------------------------------------- pointer
def test_parse_point_tags_and_strip_them():
    pts, clean = pointer.parse("Hier ist es [POINT:e1:Teilen] und dort [POINT:640,360:Export:screen2].")
    assert pts == [pointer.Point("e1", "Teilen"), pointer.Point("640,360", "Export")]
    assert clean == "Hier ist es und dort ."


def test_resolve_element_and_coordinates():
    assert pointer.resolve(pointer.Point("e1"), SCREEN) == pointer.Rect(100, 50, 40, 20)
    assert pointer.resolve(pointer.Point("12,34"), SCREEN) == pointer.Rect(12, 34, 1, 1)
    assert pointer.resolve(pointer.Point("e9"), SCREEN) is None
    assert pointer.label_for(pointer.Point("e1"), SCREEN) == "Teilen"


def test_to_cocoa_flips_y():
    assert pointer.to_cocoa(pointer.Rect(100, 50, 40, 20), 1000) == pointer.Rect(100, 930, 40, 20)


def test_point_tool_never_clicks(monkeypatch):
    shown = []
    monkeypatch.setattr(pointer, "show", lambda rect, label, **k: shown.append((rect, label)) or True)
    st = tools.LoopState(goal="wo ist teilen", last_ui=SCREEN)
    st.desktop = type("D", (), {"act": lambda *a, **k: pytest.fail("pointing must not act")})()
    r = tools.exec_point(st, {"element": "e1"})
    assert st.pointed and shown == [(pointer.Rect(100, 50, 40, 20), "Teilen")] and "Pointed" in r.observation


# ---------------------------------------------------------------- broker
def test_broker_free_kinds_skip_approver(tmp_path):
    ap = broker.AutoApprover(False)
    b = broker.Broker(ap, tmp_path / "audit.jsonl")
    assert b.check("point", "Teilen") and b.check("scroll", "down")
    assert ap.asked == []


def test_broker_denies_and_audits(tmp_path):
    audit = tmp_path / "audit.jsonl"
    b = broker.Broker(broker.AutoApprover(False), audit)
    assert b.check("click", "Senden", app="Mail") is False
    row = json.loads(audit.read_text().splitlines()[-1])
    assert row["kind"] == "click" and row["approved"] is False and row["app"] == "Mail"


def test_denied_click_stops_and_does_not_act():
    broker.use(broker.Broker(broker.AutoApprover(False), None))
    st = tools.LoopState(goal="x", last_ui=SCREEN)
    st.desktop = type("D", (), {"act": lambda *a, **k: pytest.fail("denied click must not act")})()
    r = tools.exec_click(st, {"element": "e1"})
    assert st.denied and r.observation.startswith("Not approved")


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_f8_approver_yes_and_timeout():
    import threading

    shown = []
    ap = broker.F8Approver(show=shown.append, hide=lambda: None, timeout_s=2)
    assert ap.answer_pending(True) is False  # nothing waiting: F8 starts listening as usual
    threading.Timer(0.1, lambda: ap.answer_pending(True)).start()
    assert ap.ask(broker.Request("click", "Senden")) is True
    assert shown and shown[0].endswith("§ = ja")
    quick = broker.F8Approver(show=lambda t: None, hide=lambda: None, timeout_s=0.1)
    assert quick.ask(broker.Request("click", "Senden")) is False


# ---------------------------------------------------------------- routes


FAKE_SERVER = r'''
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    if m["method"] == "initialize": res = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "fake"}}
    elif m["method"] == "tools/list": res = {"tools": [{"name": "write_cell"}, {"name": "read_cell"}]}
    elif m["method"] == "tools/call": res = {"content": [{"type": "text", "text": "ok " + m["params"]["name"]}]}
    else: res = {}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}), flush=True)
'''




def test_agent_browser_snapshot_parsing():
    snap = ('- link "Learn more" [ref=e1]\n- textbox "Suche \\"Plan\\"" [ref=e2]\n- button [ref=e3]\n- heading "x"\n'
            '- textbox "Building name" [required, ref=e4]: New building\n- button "Help" [expanded=false, ref=e5]\n')
    els = browser.parse_snapshot(snap)
    assert els == [browser.Element("e1", "link", "Learn more"), browser.Element("e2", "textbox", 'Suche "Plan"'),
                   browser.Element("e3", "button", ""), browser.Element("e4", "textbox", "Building name"),
                   browser.Element("e5", "button", "Help")]


# ---------------------------------------------------------------- packs
# ---------------------------------------------------------------- regressions found 2026-11-14
def test_no_console_script_named_jev():
    """The fastloop library ships its own `jev` command; ours must not fight it (it hung on --help)."""
    import tomllib

    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    assert "jev" not in scripts and scripts["spacedive"] == "spacedive.main:main"


def test_dialog_approver_reads_osascript(monkeypatch):
    import subprocess

    from spacedive import lang

    # The dialog's language must not depend on this Mac: with no language known yet, lang.current() asks macOS
    # (`defaults read`), and that call used to take the first faked dialog answer.
    monkeypatch.setenv("SPACEDIVE_LANG", "de")
    monkeypatch.setitem(lang._last, "code", None)
    outs = iter([(0, "button returned:Einmal erlauben, gave up:false"), (1, ""), (0, "button returned:, gave up:true"),
                 (0, "button returned:Immer erlauben, gave up:false"), (0, "button returned:Nicht jetzt, gave up:false")])

    def fake_run(*a, **k):
        cmd = a[0] if a else k.get("args")
        if not (isinstance(cmd, list) and cmd and cmd[0] == "osascript"):
            return subprocess.CompletedProcess(cmd, 0, "", "")  # any other command: answered, never a dialog answer
        code, out = next(outs)
        return subprocess.CompletedProcess(cmd, code, out, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ap = broker.DialogApprover(timeout_s=1)
    req = broker.Request("click", 'Senden "jetzt"')
    assert ap.ask(req) is True
    assert ap.ask(req) is False  # Nein
    assert ap.ask(req) is False  # timed out
    assert ap.ask(req) == "always"
    assert ap.ask(req) == "not_now"


def test_default_approver_without_terminal_is_dialog(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_APPROVE", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    ap = broker._default_approver()
    assert isinstance(ap, broker.DialogApprover if sys.platform == "darwin" else broker.AutoApprover)


# ---------------------------------------------------------------- buddy
def test_buddy_receives_point_and_state(tmp_path, monkeypatch):
    from spacedive.pointer import buddy

    monkeypatch.delenv("SPACEDIVE_BUDDY_OFF", raising=False)
    out = tmp_path / "got.jsonl"
    fake = tmp_path / "fake-buddy"
    fake.write_text(f"#!/bin/sh\ncat > {out}\n")
    fake.chmod(0o755)
    b = buddy.Buddy(fake)
    assert b.available
    assert b.state("listening") and b.state("thinking") and b.point(10, 20, "Teilen")
    b.close()
    got = [json.loads(line) for line in out.read_text().splitlines()]
    got = [m for m in got if m["cmd"] in ("show", "state", "point")]  # the cursor's part (the bubble has its own test)
    assert got == [{"cmd": "show"}, {"cmd": "state", "state": "listening"}, {"cmd": "show"}, {"cmd": "state", "state": "processing"},
                   {"cmd": "show"}, {"cmd": "point", "x": 10, "y": 20, "label": "Teilen"}]


def test_pointer_show_prefers_buddy(monkeypatch):
    from spacedive.pointer import buddy

    sent = []

    class FakeBuddy:
        available = True

        def point(self, x, y, label=""):
            sent.append((x, y, label))
            return True

    monkeypatch.setattr(buddy, "get", lambda: FakeBuddy())
    assert pointer.show(pointer.Rect(100, 50, 40, 20), "Teilen") is True
    assert sent == [(120.0, 60.0, "Teilen")]


def test_buddy_overlay_ships_with_its_notice():
    src = (ROOT / "apps/mac/buddy/OverlayWindow.swift").read_text()
    assert "THIRD-PARTY-NOTICES.md" in src and "struct CompanionScreenView: View" in src
    notices = (ROOT / "THIRD-PARTY-NOTICES.md").read_text()
    section = notices.split("## `apps/mac/buddy/OverlayWindow.swift`", 1)[1].split("\n## ", 1)[0]
    assert "Copyright (c) 2026 " in section and "Permission is hereby granted" in section


def test_risky_policy_clicks_by_itself_but_asks_before_sending(tmp_path):
    ap = broker.AutoApprover(False)
    b = broker.Broker(ap, None, policy="risky")
    assert b.check("click", "Tür") is True and b.check("type", "Breite", detail="90 cm") is True
    assert ap.asked == []
    assert b.check("click", "Absenden") is False and b.check("click", "Element löschen") is False
    assert [r.label for r in ap.asked] == ["Absenden", "Element löschen"]


def test_default_policy_is_risky(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_APPROVE", raising=False)
    assert broker.default_policy() == "risky"
    monkeypatch.setenv("SPACEDIVE_APPROVE", "ask")
    assert broker.default_policy() == "ask"


# ---------------------------------------------------------------- Spacedive for BimCraft (drawing mode)
def test_parse_plan_keeps_only_drawing_tools_and_swiss_spelling():
    from spacedive.modes import draw

    p = draw.parse_plan('ok {"say": "Raum mit den Maßen 8 auf 6.", "calls": ['
                        '{"tool": "walls_add", "args": {"points": [[0,0],[8000,0]]}}, {"tool": "save", "args": {}}, "x"]}')
    assert p["say"] == "Raum mit den Massen 8 auf 6."
    assert p["calls"] == [{"tool": "walls_add", "args": {"points": [[0, 0], [8000, 0]]}}]


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_draw_handle_runs_calls_in_order_and_stops_on_error():
    from spacedive.modes import draw

    class FakeBC:
        def __init__(self):
            self.calls = []

        def start(self):
            pass

        def selected_screen_points(self):
            return []

        def tools(self):
            return [{"name": "opening_add"}]

        def call(self, tool, args=None):
            if tool == "model_describe":
                return '{"walls": {"count": 1}}'
            if tool == "walls_list":
                return '[{"guid": "w1", "length": 8000}]'
            self.calls.append((tool, args))
            if tool == "selection_set":
                return "{}"
            if args.get("offset") == 99:
                raise RuntimeError("does not fit")
            return '{"door": "0ECe2HnIT2eQDK7BR8XFK3"}'

    bc = FakeBC()
    calls = [{"tool": "opening_add", "args": {"wall": "w1", "offset": o}} for o in (500, 2000, 99, 4000)]
    say = draw.handle("füg 4 Türen hinzu", bc=bc, planner=lambda u, m, t: {"say": "Fertig.", "calls": calls})
    assert [a["offset"] for _, a in bc.calls] == [500, 2000, 99]
    assert say.startswith("2 von 4 gemacht")
    bc2 = FakeBC()
    assert draw.handle("x", bc=bc2, planner=lambda u, m, t: {"say": "Fertig.", "calls": calls[:2]}) == "Fertig."
    assert bc2.calls[-1][0] == "selection_set"  # what Spacedive made lights up


def test_new_guids_reads_tool_outputs():
    from spacedive.modes import draw

    assert draw.new_guids('{"door": "0ECe2HnIT2eQDK7BR8XFK3"}') == ["0ECe2HnIT2eQDK7BR8XFK3"]
    assert draw.new_guids('{"level": "Level 1", "walls": ["1S3L$oMXf5QxFhv70VF6kF", "1jASxJgUzCpBzK8zFhvoC0"]}') == [
        "1S3L$oMXf5QxFhv70VF6kF", "1jASxJgUzCpBzK8zFhvoC0"]
    assert draw.new_guids("not json") == []


def test_draw_mode_only_with_env(monkeypatch):
    from spacedive.modes import draw

    monkeypatch.delenv("SPACEDIVE_MODE", raising=False)
    assert not draw.enabled()
    monkeypatch.setenv("SPACEDIVE_MODE", "bimcraft")
    assert draw.enabled()


def test_screen_points_adds_window_and_toolbar_offset():
    from spacedive.routes import bimcraft

    js = json.dumps({"pts": [[487.0, 624.0]], "win": {"sx": 22, "sy": 55, "oh": 905, "ih": 762}})
    assert bimcraft.screen_points(js) == [(509.0, 55 + 143 + 624.0)]
    assert bimcraft.screen_points('{"pts": []}') == []


def test_double_tap_turns_off_only_on_two_quick_presses():
    from spacedive.voice.hotkey import DoubleTap

    t = [0.0]
    d = DoubleTap(0.45, clock=lambda: t[0])
    assert d.hit() is False          # first press: normal
    t[0] = 0.3
    assert d.hit() is True           # second within 0.45 s: off
    t[0] = 5.0
    assert d.hit() is False          # a later press starts over
    t[0] = 8.0
    assert d.hit() is False          # slow second press is not a double tap


# ---------------------------------------------------------------- first start (setup) and single instance
def test_setup_saves_key_private_and_replaces_old(tmp_path, monkeypatch):
    from spacedive import setup

    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=old\nOTHER=1\n")
    setup.save_key("sk-or-v1-" + "a" * 30, env)
    assert env.read_text() == "OTHER=1\nOPENROUTER_API_KEY=sk-or-v1-" + "a" * 30 + "\n"
    assert oct(env.stat().st_mode & 0o777) == "0o600"


def test_setup_key_format_and_validation():
    from spacedive import setup

    assert setup.valid_key_format("sk-or-v1-" + "a" * 30) and not setup.valid_key_format("hello") and not setup.valid_key_format("sk-or-v1- x")
    good, bad = "sk-or-v1-" + "a" * 64, "sk-or-v1-" + "b" * 64
    ok = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": {}}) if r.headers["Authorization"] == f"Bearer {good}" else httpx.Response(401)))
    assert setup.validate_key(good, ok) is True and setup.validate_key(bad, ok) is False


def test_setup_run_asks_for_key_then_permissions(monkeypatch, tmp_path):
    """The whole first start with fakes: key -> permissions dialog -> later; all on -> start. With no key at all
    ("Start without a key") the same permissions come next (instant commands need them too).
    (More cases in tests/test_easyrun.py.)"""
    from spacedive import config, setup

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "ROOT", tmp_path / "code")
    from spacedive import apikey

    monkeypatch.setattr(apikey, "code_dir", lambda: tmp_path / "code")
    key = "sk-or-v1-" + "b" * 64
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": {}})))
    perms = {"accessibility": False, "input_monitoring": True, "microphone": "granted", "speech": "granted"}
    dialogs = []
    mac = setup.Mac(ask_key=lambda m: None, notify=lambda m: None, speak=lambda m: None, client=client,
                    dialog=lambda text, buttons, default: dialogs.append(buttons) or buttons[0],
                    probe=lambda: dict(perms), keychain_write=lambda k: False, open_url=lambda u: None)
    mac.ask_key = lambda m: key
    assert setup.run(mac) is False and dialogs           # key saved, Accessibility still off, "Later" pressed
    assert (tmp_path / ".env").read_text().strip() == f"OPENROUTER_API_KEY={key}"
    perms["accessibility"] = True
    (tmp_path / "runtime").mkdir(exist_ok=True)
    (tmp_path / "runtime" / "login-asked").write_text("x")
    assert setup.run(mac) is True                        # key present, permissions fine: start


def test_setup_without_any_key_goes_on_to_permissions(monkeypatch, tmp_path):
    from spacedive import apikey, config, setup

    for k in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path))
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(apikey, "code_dir", lambda: tmp_path / "code")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": {}})))
    perms = {"accessibility": False, "input_monitoring": True, "microphone": "granted", "speech": "granted"}
    dialogs, notes = [], []
    mac = setup.Mac(ask_key=lambda m: None, notify=notes.append, speak=lambda m: None, client=client,
                    dialog=lambda text, buttons, default: dialogs.append(buttons) or buttons[0],
                    probe=lambda: dict(perms), keychain_write=lambda k: False, open_url=lambda u: None,
                    buddy_ok=lambda: False)
    assert setup.run(mac) is False and dialogs          # no key is fine, but Accessibility is still off
    assert any("without a model" in n for n in notes)


def test_single_instance_pid_file(tmp_path):
    import os

    from spacedive import single

    f = tmp_path / "spacedive.pid"
    assert single.already_running(f) is False
    f.write_text("99999999")                         # a pid that does not exist
    assert single.already_running(f) is False
    f.write_text(str(os.getppid()))                  # a live process that is not us
    assert single.already_running(f) is True
    single.remember(f)
    assert single.already_running(f) is False        # our own pid does not count


def test_data_dir_follows_jev_home(monkeypatch, tmp_path):
    import importlib

    from spacedive import config

    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path))
    importlib.reload(config)
    try:
        assert config.DATA == tmp_path and config.ROOT != tmp_path
    finally:
        monkeypatch.delenv("SPACEDIVE_HOME")
        importlib.reload(config)


# ---------------------------------------------------------------- the router: Spacedive for everything
def test_router_decides_and_falls_back_to_desktop():
    from spacedive import router

    av = {"desktop": "d", "browser": "b", "draw": "w", "excel": "x", "ignore": "i"}
    assert router.decide("such im Web", av, chat=lambda s, u, **k: {"route": "browser"}) == "browser"
    assert router.decide("???", av, chat=lambda s, u, **k: {"route": "teleport"}) == "desktop"   # unknown → desktop
    assert router.decide("x", {"desktop": "d"}, chat=lambda *a, **k: pytest.fail("no model call with one route")) == "desktop"






def test_web_agent_loop_with_fake_browser():
    from spacedive.modes import web_agent
    from spacedive.routes.browser import Element

    class FakeBrowser:
        last: list = []

        def __init__(self):
            self.log = []

        def snapshot_text(self):
            return '- link "Learn more" [ref=e1]'

        def snapshot(self):
            self.last = [Element("e1", "link", "Learn more")]
            return self.last

        def open(self, url):
            self.log.append(("open", url))

        def click(self, ref):
            self.log.append(("click", ref))

    steps = iter([{"action": "open", "url": "https://example.com"}, {"action": "click", "ref": "e1"},
                  {"action": "done", "say": "Ich habe den Link angeklickt."}])
    b = FakeBrowser()
    assert web_agent.run("öffne example.com und klick Learn more", browser=b, chat=lambda *a, **k: next(steps)) == "Ich habe den Link angeklickt."
    assert b.log == [("open", "https://example.com"), ("click", "e1")]




def test_router_falls_back_to_desktop_when_the_model_fails():
    from spacedive import router

    def boom(*a, **k):
        raise RuntimeError("no network")

    assert router.decide("x", {"desktop": "d", "browser": "b"}, chat=boom) == "desktop"
