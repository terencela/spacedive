"""Instant commands (no model), the run modes (Drive, Background, Dry run), stable signing, the doctor's plain-word
fix list and the no-key demo. Fakes only: no real screen, mouse, keyboard, mic, keychain or permission prompt."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from spacedive.act import dry, run_mode
from spacedive.fast import instant

ROOT = Path(__file__).resolve().parents[1]
APPS = lambda: ["Safari", "Finder", "Notes", "Google Chrome"]  # noqa: E731


def m(text, **kw):
    return instant.match(text, apps=APPS, **kw)


# ---------------------------------------------------------------- 1. the grammar, English and German


@pytest.mark.parametrize("text, kind, lines", [
    ("scroll down", "scroll", 9), ("scroll up", "scroll", -9), ("scroll down 5", "scroll", 15),
    ("scroll down a bit", "scroll", 3), ("scroll up a lot", "scroll", -24), ("please scroll down.", "scroll", 9),
    ("scroll nach unten", "scroll", 9), ("runterscrollen", "scroll", 9), ("hoch scrollen", "scroll", -9),
    ("ein bisschen runterscrollen", "scroll", 3), ("scroll runter 4", "scroll", 12), ("bitte nach oben scrollen", "scroll", -9),
])
def test_scroll_phrases(text, kind, lines):
    got = m(text)
    assert got is not None and got.kind == kind and got.lines == lines


@pytest.mark.parametrize("text, key, mods", [
    ("next tab", "code:48", ("control",)), ("previous tab", "code:48", ("control", "shift")),
    ("go to the next tab", "code:48", ("control",)), ("nächster Tab", "code:48", ("control",)),
    ("vorheriger Tab", "code:48", ("control", "shift")), ("zoom in", "=", ("command",)), ("zoom out", "-", ("command",)),
    ("reinzoomen", "=", ("command",)), ("rauszoomen", "-", ("command",)), ("vergrößern", "=", ("command",)),
    ("press cmd+t", "t", ("command",)), ("press command shift p", "p", ("shift", "command")),
    ("drück Befehl T", "t", ("command",)), ("press return", "code:36", ()), ("drücke die Enter Taste", "code:36", ()),
    ("press ctrl+c", "c", ("control",)),
])
def test_keys_tabs_and_zoom(text, key, mods):
    got = m(text)
    assert got is not None and got.kind == "press" and (got.key, got.mods) == (key, mods)


@pytest.mark.parametrize("text, button, count", [
    ("click", "left", 1), ("click here", "left", 1), ("double click", "left", 2), ("double-click", "left", 2),
    ("right click", "right", 1), ("klick", "left", 1), ("hier klicken", "left", 1), ("Doppelklick", "left", 2),
    ("Rechtsklick", "right", 1),
])
def test_clicks_at_the_pointer(text, button, count):
    got = m(text)
    assert got is not None and got.kind == "click" and (got.button, got.count) == (button, count)


def test_type_open_and_folders():
    assert m("type hello").text == "hello" and m("tippe hallo welt").text == "hallo welt"
    assert m('type "hi, and then bye"').text == "hi, and then bye"  # quoted: literal, even with task words
    assert m("open Safari") == instant.Instant("open_app", text="Safari")
    assert m("öffne Safari").text == "Safari" and m("Safari öffnen").text == "Safari"
    assert m("open google chrome").text == "Google Chrome" and m("open the Notes app").text == "Notes"
    assert m("open the Downloads folder") == instant.Instant("open_folder", text="downloads")
    assert m("öffne den Downloads-Ordner").text == "downloads" and m("open Downloads").text == "downloads"
    assert m("öffne den Papierkorb").text == "trash"


@pytest.mark.parametrize("text", [
    "type a reply to Anna", "tippe eine Antwort an Anna", "open the invoice", "open Safari and go to youtube",
    "öffne Safari und geh zu YouTube", "scroll down to the comments", "press the big red button", "click the Save button",
    "again", "a little more", "open the folder up there", "scroll down 99", "hello there", "",
])
def test_tasks_go_to_the_model(text):
    assert m(text) is None  # "again" without a scroll before it is not a command either


def test_again_and_a_little_more_repeat_the_last_scroll_within_15_s():
    last = (100.0, 9)
    assert m("again", last_scroll=last, now=110.0) == instant.Instant("repeat", lines=9)
    assert m("nochmal", last_scroll=last, now=110.0).lines == 9
    half = m("a little more", last_scroll=last, now=110.0)
    assert half.kind == "repeat" and half.lines == 5 and half.scale == 0.5
    assert m("noch ein bisschen", last_scroll=(100.0, -9), now=101.0).lines == -5
    assert m("again", last_scroll=last, now=116.0) is None  # too late: goes to the model


def test_matching_is_fast():
    t0 = time.perf_counter()
    for _ in range(200):
        m("scroll down a bit")
        m("open the invoice")
    assert (time.perf_counter() - t0) / 400 < 0.002  # well under 2 ms each


# ---------------------------------------------------------------- 2. running: gate, modes, repeat


def runner(**kw):
    hands = instant.FakeHands()
    gate = kw.pop("gate", Mock(return_value=True))
    shown = []
    clock = kw.pop("clock", None) or (lambda: 1000.0)
    r = instant.Runner(hands, gate=gate, show=lambda label, at: shown.append((label, at)), apps=APPS, clock=clock,
                       front=lambda: "Safari", **kw)
    return r, hands, gate, shown


def test_runs_through_the_gate_and_posts_in_drive(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    r, hands, gate, _ = runner()
    assert r.handle("scroll down") == "Scroll down 3"
    assert r.handle("press cmd+t") == "Press ⌘T"
    assert r.handle("open Safari") == "Open Safari"
    assert r.handle("open the invoice") is None
    assert hands.done == [("scroll", 9), ("press", "t", ("command",)), ("open_app", "Safari", False)]
    assert [c.args[0] for c in gate.call_args_list] == ["scroll", "key", "open_app"]
    assert gate.call_args_list[1].args[2] == "Safari"  # the app in front is passed to the gate


def test_a_refused_command_posts_nothing(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    r, hands, _, _ = runner(gate=Mock(return_value=False))
    assert r.handle('type "delete everything"').startswith("Not approved")
    assert hands.done == []


def test_dry_run_shows_at_the_pointer_and_posts_nothing(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "dry_run")
    r, hands, gate, shown = runner()
    assert r.handle("click") == "[dry] Click" and r.handle("type hello") == "[dry] Type “hello”"
    assert hands.done == [] and gate.call_count == 0
    assert shown[0] == ("Click", (500.0, 400.0))
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    assert r.handle("click", dry=True) == "[dry] Click" and hands.done == []  # --dry-run wins over the setting


def test_background_opens_without_coming_forward(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "background")
    r, hands, _, _ = runner()
    r.handle("open Safari")
    r.handle("open the Downloads folder")
    assert hands.done == [("open_app", "Safari", True), ("open_folder", "downloads", True)]


def test_again_repeats_the_scroll_that_ran(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    now = [1000.0]
    r, hands, _, _ = runner(clock=lambda: now[0])
    r.handle("scroll up a lot")
    now[0] += 5
    r.handle("again")
    r.handle("a little more")
    now[0] += 20
    assert r.handle("again") is None
    assert hands.done == [("scroll", -24), ("scroll", -24), ("scroll", -12)]


def test_click_needs_a_pointer(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    r, hands, _, _ = runner()
    hands.at = None
    assert "Point at" in r.handle("click") and hands.done == []


def test_the_real_gate_is_the_approval_broker(monkeypatch):
    from spacedive import broker

    seen = []

    class B:
        def check(self, kind, label, **kw):
            seen.append((kind, label, kw.get("route")))
            return True

    monkeypatch.setattr(broker, "get", lambda: B())
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    r = instant.Runner(instant.FakeHands(), apps=APPS, front=lambda: "Notes")
    r.handle("press cmd+t")
    assert seen == [("key", "Press ⌘T", "instant")]


# ---------------------------------------------------------------- 3. the talk-key path: one 1 ms hook for both


def test_fast_on_final_runs_instant_commands_after_the_key_words(monkeypatch):
    from spacedive.fast.core import Fast
    from spacedive.fast.keys import FakeSink

    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    r, hands, _, _ = runner()
    f = Fast(sink=FakeSink(), listen=False, commands=r)
    assert f.on_final("scroll down") == "Scroll down 3" and hands.done == [("scroll", 9)]
    assert f.on_final("open the invoice") is None  # the router gets it
    assert f.on_partial("scroll down a") is False and f.on_partial("scroll down a bit") is True  # held from the model
    assert f.on_partial("open Safari") is True and f.on_partial("open Safari and") is False
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "dry_run")
    assert f.on_final("next tab") == "[dry] Press ⌃⇥" and len(hands.done) == 1


def test_main_handle_uses_instant_commands_without_the_model(monkeypatch):
    from spacedive import fast, main
    from spacedive.fast.core import Fast
    from spacedive.fast.keys import FakeSink

    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    r, hands, _, _ = runner()
    fast.use(Fast(sink=FakeSink(), listen=False, commands=r))
    try:
        brain = Mock()
        assert main.handle(brain, Mock(), "öffne Safari", dry=False) is True
        brain.evaluate.assert_not_called()
        assert hands.done == [("open_app", "Safari", False)]
    finally:
        fast.use(None)


# ---------------------------------------------------------------- 4. modes


def test_run_mode_setting_legacy_click_and_override(monkeypatch):
    from spacedive.act import mouse

    monkeypatch.delenv("SPACEDIVE_RUN_MODE", raising=False)
    monkeypatch.setenv("SPACEDIVE_CLICK", "mouse")
    assert run_mode.current() == "drive" and mouse.mode() == "mouse"
    monkeypatch.setenv("SPACEDIVE_CLICK", "ax")
    assert run_mode.current() == "background" and mouse.mode() == "ax"  # the old switch still means background
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "dry-run")
    assert run_mode.dry() and mouse.mode() == "ax"  # dry run never moves the pointer
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    with run_mode.forced("dry_run"):
        assert run_mode.current() == "dry_run"
        seen = []
        t = threading.Thread(target=lambda: seen.append(run_mode.current()))
        t.start()
        t.join()
        assert seen == ["drive"]  # the override is for this command's thread only
    assert run_mode.current() == "drive"
    with pytest.raises(ValueError):
        with run_mode.forced("sideways"):
            pass


def test_mode_is_a_setting(tmp_path, monkeypatch):
    from spacedive import settings

    monkeypatch.setenv("SPACEDIVE_SETTINGS_FILE", str(tmp_path / ".env"))
    monkeypatch.setattr(settings, "running", lambda: [])
    assert settings.current({})["mode"] == "drive"
    r = settings.set_value("mode", "dry-run")
    assert r["value"] == "dry_run" and "SPACEDIVE_RUN_MODE=dry_run" in (tmp_path / ".env").read_text()
    assert settings.current()["mode"] == "dry_run"
    with pytest.raises(ValueError):
        settings.set_value("mode", "turbo")
    swift = (ROOT / "apps/mac/buddy/Settings.swift").read_text()
    panel = (ROOT / "apps/mac/buddy/Panel.swift").read_text()
    assert '("dry_run", "Rehearse"' in panel and "PanelStore.pilots" in swift and 'model.binding(\\.mode, "mode")' in swift


def test_background_clicks_go_to_the_app_and_never_move_the_pointer(monkeypatch):
    from spacedive.see import desktop as d

    posted = []

    class Q:
        kCGEventMouseMoved, kCGMouseButtonLeft, kCGMouseButtonRight = 5, 0, 1
        kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventRightMouseDown, kCGEventRightMouseUp = 1, 2, 3, 4
        kCGHIDEventTap, kCGMouseEventClickState = 0, 1

        @staticmethod
        def CGEventCreateMouseEvent(_src, t, at, _btn):
            return (t, at)

        @staticmethod
        def CGEventSetIntegerValueField(*a):
            pass

        @staticmethod
        def CGEventPost(_tap, ev):
            posted.append(("hid", ev[0]))

        @staticmethod
        def CGEventPostToPid(pid, ev):
            posted.append((pid, ev[0]))

    monkeypatch.setattr(d, "Quartz", Q)
    monkeypatch.setattr(d.actions, "frontmost_pid", lambda: 4242)
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "background")
    d.Desktop._click(10, 20)
    assert posted == [(4242, 1), (4242, 2)]  # no move event, nothing through the HID tap
    posted.clear()
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "drive")
    monkeypatch.setattr(d, "_own_move", lambda x, y: None)
    d.Desktop._click(10, 20)
    assert posted[0] == ("hid", 5)


def _agent(desktop, screen_state):
    from spacedive.act import agent as loop

    a = loop.Agent.__new__(loop.Agent)
    a.screenshots, a.pending_text, a.on_step, a.text_model = False, None, None, True
    a.stale_streak = a.blocked_grace = a.vision_tries = 0
    a.last_decision, a.failures, a.record_dir, a.locate = None, ("", 0), None, None
    a.cancel, a.drag_tried, a.vision_seen = threading.Event(), True, set()
    a.desktop = desktop
    a.state = {"screen": screen_state, "decision": None, "goal": "open old.zip", "history": [], "decisions": [],
               "status": "ready", "started_at": time.perf_counter(), "record": False, "text_calls": []}
    return a


def test_dry_run_agent_plans_one_step_shows_it_and_posts_nothing(monkeypatch):
    from spacedive.act import agent as loop
    from spacedive.brain import multimodal
    from spacedive.pointer import buddy
    from spacedive.see.desktop import fingerprint

    s = {"app": "Finder", "pid": 1, "title": "Documents", "url": "", "text": "Documents",
         "actions": [{"id": "e1", "kind": "click", "label": "old.zip", "role": "row", "node": 10,
                      "rect": {"x": 100.0, "y": 200.0, "w": 40.0, "h": 20.0}},
                     {"id": "wait", "kind": "wait", "label": "Wait"}],
         "marker": [1, "Documents", []], "page_key": [1, "Documents", []], "guards": {}}
    s["fingerprint"] = fingerprint(s)
    real = Mock(fresh=Mock(return_value=True), observe=Mock(return_value=s))
    flown = []
    monkeypatch.setattr(buddy, "get", lambda: Mock(fly_before_act=lambda a, v: flown.append(a["label"])))
    monkeypatch.setattr(loop, "choose", lambda *a, **k: {
        "choice": "e1", "operation": "CLICK", "target": "1", "confidence": 0.9, "probabilities": {"e1": 0.9},
        "latency_ms": 5, "usage": {}, "selected_text": None, "batch": []})
    a = _agent(dry.DryDesktop(real, show_fn=lambda *x: None), s)
    for _ in a.run():
        pass
    assert a.state["status"] == "dry_run" and len(a.state["history"]) == 1
    real.act.assert_not_called()
    assert a.desktop.planned == [{"kind": "click", "label": "old.zip", "at": (120.0, 210.0), "text": None}]
    assert flown == ["old.zip"]  # the buddy pointed at the target
    assert dry.summary(a.desktop.planned) == "Dry run: I would click old.zip. Nothing was clicked."


def test_cli_takes_a_command_and_dry_run(monkeypatch, capsys):
    from spacedive import fast, main
    from spacedive.fast.core import Fast
    from spacedive.fast.keys import FakeSink

    r, hands, _, shown = runner()
    fast.use(Fast(sink=FakeSink(), listen=False, commands=r))
    monkeypatch.setattr(main, "Brain", Mock(side_effect=AssertionError("no model for an instant command")))
    monkeypatch.setattr("sys.argv", ["spacedive", "--dry-run", "open the Downloads folder"])
    try:
        main._main()
    finally:
        fast.use(None)
    assert "[dry] Open Downloads" in capsys.readouterr().out and hands.done == [] and shown


# ---------------------------------------------------------------- 5. doctor: names only, plain-word fixes


def test_doctor_lists_key_names_never_values(tmp_path, monkeypatch):
    from spacedive import doctor

    secret = "sk-or-v1-" + "a1b2c3d4" * 8
    lines = doctor.key_names(environ={"OPENROUTER_API_KEY": secret}, env_file={"GEMINI_API_KEY": "AIza" + "x" * 30},
                             keychain_read=lambda account: "el-secret-value" if account == "elevenlabs" else "")
    text = "\n".join(lines)
    assert "OPENROUTER_API_KEY" in text and "found in environment" in text and 'account "elevenlabs"' in text
    assert secret[:8] not in text and "a1b2" not in text and "el-secret" not in text and "AIza" not in text
    out = doctor.render([doctor.key_check(secret, "environment", "ok")], "Spacedive", lines)
    assert "a1b2" not in out and "values are never shown" in out


def test_doctor_fix_list_names_the_settings_page_and_the_demo():
    from spacedive import doctor

    checks = doctor.evaluate({"accessibility": False, "input_monitoring": True, "microphone": "granted", "speech": "granted",
                              "screen_recording": True}, "Spacedive", 15, "/Applications/Spacedive.app", vision=True)
    checks.append(doctor.key_check("", "", None))
    fixes = doctor.to_fix(checks)
    assert len(fixes) == 2
    assert fixes[0].startswith("Accessibility is off: System Settings > Privacy & Security > Accessibility")
    assert "open 'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility'" in fixes[0]
    assert "spacedive demo" in fixes[1]
    out = doctor.render(checks, "Spacedive")
    assert "To fix (2):" in out and "  1. Accessibility is off" in out
    assert doctor.to_fix([c for c in checks if c.status == "ok"]) == []


def test_doctor_signing_and_mode(tmp_path, monkeypatch):
    from spacedive import doctor

    app = tmp_path / "Spacedive.app"
    (app / "Contents" / "Resources").mkdir(parents=True)
    c = doctor.signing_check(app)
    assert c.status == "optional" and "ad-hoc" in c.detail and "install-app.sh" in c.fix and not c.required
    (app / "Contents" / "Resources" / "signed-with").write_text("stable:ABC123\n")
    assert doctor.signing_check(app).status == "ok"
    monkeypatch.setenv("SPACEDIVE_RUN_MODE", "background")
    assert "Background" in doctor.mode_check().detail


# ---------------------------------------------------------------- 6. stable signing (stub tools: no real keychain)


STUB_SECURITY = r"""#!/bin/sh
echo "security $*" >> "$LOG"
case "$1" in
  find-certificate) [ -f "$STATE/imported" ] && echo "SHA-1 hash: ABCDEF0123456789ABCDEF0123456789ABCDEF01" ;;
  create-keychain) touch "$4" ;;
  import) touch "$STATE/imported" ;;
  list-keychains) [ "$4" = "-s" ] || echo '    "/home/x/Library/Keychains/login.keychain-db"' ;;
esac
exit 0
"""
STUB_OPENSSL = r"""#!/bin/sh
echo "openssl $1" >> "$LOG"
case "$1" in
  rand) echo 00112233445566778899aabbccddeeff ;;
  req) for a in "$@"; do case "$prev" in -keyout|-out) echo x > "$a" ;; esac; prev="$a"; done ;;
  pkcs12) for a in "$@"; do case "$prev" in -out) echo x > "$a" ;; esac; prev="$a"; done ;;
esac
exit 0
"""


def _stubs(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in (("security", STUB_SECURITY), ("openssl", STUB_OPENSSL), ("codesign", "#!/bin/sh\necho \"codesign $*\" >> \"$LOG\"\n")):
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "LOG": str(tmp_path / "log"), "STATE": str(state), "HOME": str(tmp_path / "home"),
           "SPACEDIVE_SIGN_KEYCHAIN": str(tmp_path / "kc" / "spacedive-signing.keychain-db"),
           "SPACEDIVE_SIGN_DIR": str(tmp_path / "support"), "SECURITY": str(bin_ / "security"),
           "OPENSSL": str(bin_ / "openssl"), "CODESIGN": str(bin_ / "codesign")}
    return env


def test_local_identity_is_made_once_in_its_own_keychain(tmp_path):
    env = _stubs(tmp_path)
    script = ROOT / "apps/mac/app/local-identity.sh"
    first = subprocess.run(["/bin/sh", str(script)], env=env, capture_output=True, text=True, timeout=30)
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == "ABCDEF0123456789ABCDEF0123456789ABCDEF01"
    log = (tmp_path / "log").read_text()
    assert "create-keychain" in log and "login.keychain" not in log.split("create-keychain")[1].splitlines()[0]
    assert "-T /usr/bin/codesign" in log and "set-key-partition-list" in log
    assert "list-keychains -d user -s" in log  # the search list is put back after create-keychain
    pw = tmp_path / "support" / "signing-keychain.pass"
    assert oct(pw.stat().st_mode & 0o777) == "0o600"
    (tmp_path / "log").write_text("")
    again = subprocess.run(["/bin/sh", str(script)], env=env, capture_output=True, text=True, timeout=30)
    assert again.stdout.strip() == first.stdout.strip() and "create-keychain" not in (tmp_path / "log").read_text()


def test_local_identity_refuses_the_login_keychain(tmp_path):
    env = {**_stubs(tmp_path), "SPACEDIVE_SIGN_KEYCHAIN": str(tmp_path / "login.keychain-db")}
    r = subprocess.run(["/bin/sh", str(ROOT / "apps/mac/app/local-identity.sh")], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and "refusing" in r.stderr and not (tmp_path / "log").exists()


def test_sign_stable_signs_with_the_identity_and_restores_the_search_list(tmp_path):
    env = _stubs(tmp_path)
    app = tmp_path / "Spacedive.app"
    app.mkdir()
    r = subprocess.run(["/bin/sh", str(ROOT / "apps/mac/app/sign-stable.sh"), str(app), "--deep"], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    log = (tmp_path / "log").read_text().splitlines()
    sign = next(ln for ln in log if ln.startswith("codesign"))
    assert "--sign ABCDEF0123456789ABCDEF0123456789ABCDEF01" in sign and "--deep" in sign and sign.endswith(str(app))
    assert log[-1].startswith("security list-keychains -d user -s") and "spacedive-signing" not in log[-1]


def test_build_scripts_offer_stable_signing():
    build = (ROOT / "apps/mac/app/build.sh").read_text()
    assert "--stable) STABLE=1" in build and "local-identity.sh" in build
    inst = (ROOT / "apps/mac/app/install-app.sh").read_text()
    assert 'STABLE="${SPACEDIVE_STABLE_SIGN:-1}"' in inst and "sign-stable.sh" in inst
    assert "permissions kept" in inst  # a rebuild with the same identity does not reset the grants
    for f in ("build.sh", "install-app.sh", "local-identity.sh", "sign-stable.sh"):
        assert subprocess.run(["/bin/zsh" if f == "build.sh" else "/bin/sh", "-n", str(ROOT / "apps/mac/app" / f)]).returncode == 0


# ---------------------------------------------------------------- 7. demo: no key, no network, dry run


def test_demo_picks_a_real_control_and_posts_nothing(monkeypatch):
    from spacedive import demo

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    shown, lines = [], []
    r, hands, gate, _ = runner()
    screen = {"app": "Finder", "actions": [
        {"kind": "click", "label": "Back", "rect": {"x": 0, "y": 0, "w": 10, "h": 10}},
        {"kind": "click", "label": "Downloads", "rect": {"x": 100, "y": 50, "w": 80, "h": 20}},
        {"kind": "wait", "label": "Wait"}]}
    assert demo.run("click Downloads", observe=lambda: screen, out=lines.append, show=lambda l, at: shown.append((l, at)),
                    commands=r) == 0
    text = "\n".join(lines)
    assert "would click Downloads in Finder" in text and "No key" in text
    assert shown[-1] == ("would click Downloads in Finder", (140.0, 60.0))
    assert hands.done == [] and gate.call_count == 0
    assert demo.pick("", screen["actions"])["label"] == "Back"
    assert demo.pick("anything", [{"kind": "wait", "label": "Wait"}]) is None


def test_demo_explains_when_the_screen_cannot_be_read():
    from spacedive import demo

    lines = []

    def boom():
        raise PermissionError("no accessibility")

    r, _, _, _ = runner()
    assert demo.run("", observe=boom, out=lines.append, show=lambda *a: None, commands=r) == 1
    assert "spacedive doctor" in lines[-1]
