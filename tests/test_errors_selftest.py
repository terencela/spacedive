"""`spacedive try` checks a command the way real commands are planned (Brain().evaluate), with fakes only."""
from __future__ import annotations

from types import SimpleNamespace

from spacedive import selftest


def plan(action, **args):
    return lambda text, front: SimpleNamespace(utterance=text, action=action, args=args, confidence=0.9)


def test_command_step_passes_when_open_safari_plans_open_app_safari():
    seen = []

    def evaluate(text, front):
        seen.append((text, front))
        return SimpleNamespace(action="open_app", args={"app": "Safari"})

    r = selftest.step_command(evaluate=evaluate)
    assert r.name == "command" and r.status == "pass" and "open_app Safari" in r.detail
    assert seen == [("open Safari", "Finder")]


def test_command_step_fails_on_a_wrong_plan_an_error_or_no_model():
    assert selftest.step_command(evaluate=plan("open_website", url="https://safari.com")).status == "fail"
    r = selftest.step_command(evaluate=lambda t, f: (_ for _ in ()).throw(RuntimeError("HTTP 424")))
    assert r.status == "fail" and "424" in r.detail and r.fix
    r = selftest.step_command(evaluate=lambda t, f: (_ for _ in ()).throw(SystemExit("TYPESAFE_API_KEY is not set")))
    assert r.status == "fail" and "spacedive key" in r.fix
    r = selftest.step_command(evaluate=plan("no_model"))
    assert r.status == "fail" and "No model yet" in r.fix


def test_the_real_path_is_brain_evaluate(monkeypatch):
    from spacedive.brain import brain

    calls = []

    class FakeBrain:
        def evaluate(self, text, front=None):
            calls.append((text, front))
            return SimpleNamespace(action="open_app", args={"app": "Safari"})

    monkeypatch.setattr(brain, "Brain", FakeBrain)
    assert selftest.step_command().status == "pass" and calls == [("open Safari", "Finder")]


def test_run_includes_the_command_step():
    R = selftest.Result
    rs = selftest.run(out=lambda *_: None, steps={
        "key": lambda: None, "router": lambda: None, "decision": lambda: None, "voice": lambda: None,
        "elevenlabs": lambda: None, "mic": lambda: None,
        "command": lambda: R("command", "pass", 300, "open_app Safari")})
    assert [r.name for r in rs] == ["command"]
