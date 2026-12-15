"""First run with no model at all: Spacedive starts, instant commands work, every other command gets one line."""
from __future__ import annotations

from unittest.mock import Mock

import pytest

from spacedive import config, setup
from spacedive.brain import guard, providers
from spacedive.brain.brain import Brain, Plan


@pytest.fixture
def no_keys(monkeypatch):
    for k in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "SPACEDIVE_LOCAL", "AUTODO_LOCAL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "TYPESAFE_API_KEY", "")
    monkeypatch.setenv("SPACEDIVE_LANG", "en")


def test_nothing_configured_is_no_model(no_keys):
    assert providers.no_model() is True


def test_any_real_brain_is_a_model(no_keys, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-x")
    assert providers.no_model() is False
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setenv("TYPESAFE_API_KEY", providers.SENTINEL_KEY)  # a zero-key provider was wired up
    assert providers.no_model() is False
    monkeypatch.delenv("TYPESAFE_API_KEY")
    monkeypatch.setenv("SPACEDIVE_ZERO_KEY", "on")
    monkeypatch.setattr(providers, "codex_status", lambda *a, **k: {"ok": True})
    assert providers.no_model() is False  # the ChatGPT plan answers


def test_brain_starts_and_answers_with_one_line(no_keys, monkeypatch):
    brain = Brain()  # used to stop with "TYPESAFE_API_KEY is not set"
    monkeypatch.setattr(brain.http, "post", Mock(side_effect=AssertionError("no network without a model")))
    plan = brain.evaluate("write an email to Anna")
    assert plan.action == "no_model"
    assert guard.reroute(plan) is plan  # never turned into a screen task that would need a model

    from spacedive import main

    line = main.execute(plan)
    assert line == providers.no_model_line()
    assert "codex login" in line and "scroll down" in line and "\n" not in line


def test_brain_still_refuses_a_missing_key_when_a_model_is_set_up(no_keys, monkeypatch):
    monkeypatch.setattr(providers, "no_model", lambda: False)
    with pytest.raises(SystemExit):
        Brain()


def test_instant_commands_need_no_model(no_keys):
    from spacedive.fast import instant

    out = instant.Runner(show=lambda *a, **k: None).handle("scroll down a bit", dry=True)
    assert out and "scroll" in out.lower()


def test_onboarding_window_replaces_the_key_dialog(no_keys, monkeypatch):
    from spacedive import apikey

    monkeypatch.setattr(apikey, "current", lambda **kw: (apikey.KeyStatus("missing", "No OpenRouter key found."), None))
    notes: list[str] = []
    mac = setup.Mac(ask_key=Mock(side_effect=AssertionError("no osascript dialog in front of the onboarding")),
                    notify=notes.append, speak=Mock(), zero_key=lambda: [], client=Mock(), buddy_ok=lambda: True)
    assert setup.ensure_key(mac) is True
    assert "without a model" in notes[0] and "spacedive demo" in notes[0]


def test_chatgpt_plan_comes_first(no_keys, monkeypatch):
    from spacedive import apikey

    monkeypatch.setattr(apikey, "current", lambda **kw: (apikey.KeyStatus("missing", "No OpenRouter key found."), None))
    notes: list[str] = []
    rows = lambda: [{"id": "chatgpt", "status": "ok", "label": "ChatGPT plan (Codex CLI)"}]  # noqa: E731
    mac = setup.Mac(ask_key=Mock(side_effect=AssertionError("no dialog")), notify=notes.append, speak=Mock(),
                    zero_key=rows, client=Mock(), buddy_ok=lambda: True)
    assert setup.ensure_key(mac) is True and "ChatGPT plan" in notes[0]


def test_dialog_offers_starting_without_a_key(monkeypatch):
    import subprocess

    monkeypatch.setenv("SPACEDIVE_LANG", "en")
    shown: list[str] = []
    monkeypatch.setattr(setup, "_osa", lambda script, timeout=600: shown.append(script) or subprocess.CompletedProcess([], 1, "", ""))
    assert setup.ask_key() is None
    assert '"Start without a key"' in shown[0] and "instant commands" in shown[0]


def test_panel_says_instant_commands_only(no_keys):
    from spacedive.pointer import feed

    assert feed.model_label() == "instant commands only"


def test_partial_never_acts_on_the_no_model_line(no_keys):
    from spacedive.voice.partials import evaluate_partial

    plan = Plan("write an email", "no_model", 1.0)
    assert evaluate_partial(plan, silent_ms=0, is_final=False).decision == "wait"
    assert evaluate_partial(plan, silent_ms=0, is_final=True).decision == "act"
