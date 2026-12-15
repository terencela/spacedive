"""Zero-key start (spacedive/brain/providers.py, doctor, onboarding, `spacedive demo`). Fakes only: the real Codex CLI is
never run, no request leaves this Mac, nothing is drawn, no audio plays."""
from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from spacedive import doctor, setup
from spacedive.brain import multimodal, providers


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "SPACEDIVE_PROVIDER", "SPACEDIVE_LOCAL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SPACEDIVE_ZERO_KEY", "on")
    providers._status_cache.clear()
    yield
    providers.uninstall()
    providers._status_cache.clear()


def fake_codex(tmp_path: Path) -> Path:
    exe = tmp_path / "bin" / "codex"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    tmp_path.joinpath("bin").chmod(0o755)
    return exe


class FakeRun:
    """Answers the Codex CLI commands we run; records every argv, env and stdin."""

    def __init__(self, login="Logged in using ChatGPT", features="shell_tool stable true\nunified_exec beta false\nplugins x y",
                 answer='{"ok": true}', exit=0, servers="[]", servers_exit=0):
        self.login, self.features, self.answer, self.exit = login, features, answer, exit
        self.servers, self.servers_exit = servers, servers_exit
        self.calls: list[dict] = []

    def __call__(self, argv, *, timeout=15, input=None, cwd=None):
        self.calls.append({"argv": argv, "input": input, "cwd": cwd})
        if argv[1:3] == ["login", "status"]:
            return subprocess.CompletedProcess(argv, 0 if "Logged in" in self.login else 1, self.login, "")
        if argv[1:3] == ["features", "list"]:
            return subprocess.CompletedProcess(argv, 0, self.features, "")
        if argv[-3:] == ["mcp", "list", "--json"]:
            return subprocess.CompletedProcess(argv, self.servers_exit, self.servers, "")
        if argv[1:3] == ["exec", "--help"]:
            return subprocess.CompletedProcess(argv, 0, "--sandbox --output-schema --output-last-message --ephemeral --color -i", "")
        if "exec" in argv:
            out = argv[argv.index("--output-last-message") + 1]
            Path(out).write_text(self.answer)
            return subprocess.CompletedProcess(argv, self.exit, "", "")
        raise AssertionError(argv)


# ---------------------------------------------------------------- finding and trusting the Codex CLI


def test_find_codex_takes_only_a_trusted_absolute_path(tmp_path, monkeypatch):
    exe = fake_codex(tmp_path)
    assert providers.find_codex({"SPACEDIVE_CODEX_BIN": str(exe)}) == str(exe)
    assert providers.find_codex({"SPACEDIVE_CODEX_BIN": "bin/codex"}) is None  # relative: refused
    exe.chmod(0o757)  # anyone may replace it
    assert providers.find_codex({"SPACEDIVE_CODEX_BIN": str(exe)}) is None
    exe.chmod(0o755)
    monkeypatch.setattr(providers, "_known_folders", lambda home: [])
    assert providers.find_codex({"PATH": f"{exe.parent}:relative/dir:"}) == str(exe)


def test_child_env_never_carries_our_keys(tmp_path):
    exe = fake_codex(tmp_path)
    env = providers.child_env(str(exe), {"HOME": "/home/x", "OPENROUTER_API_KEY": "sk-or-v1-secret", "GEMINI_API_KEY": "g",
                                          "OPENAI_API_KEY": "sk-x", "LANG": "en_US.UTF-8", "PATH": "/evil"})
    assert "OPENROUTER_API_KEY" not in env and "GEMINI_API_KEY" not in env and "OPENAI_API_KEY" not in env
    assert env["HOME"] == "/home/x" and str(exe.parent) in env["PATH"] and "/evil" not in env["PATH"]


@pytest.mark.parametrize("text,code,want", [("Logged in using ChatGPT", 0, "plan"), ("Logged in using an API key", 0, "key"),
                                            ("Not logged in", 1, "out"), ("???", 0, "unclear")])
def test_sign_in_is_classified_never_shown(text, code, want):
    assert providers.sign_in("/x/codex", lambda argv, **k: subprocess.CompletedProcess(argv, code, text, "")) == want


def test_codex_status_fails_closed_without_a_shell_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(fake_codex(tmp_path)))
    assert providers.codex_status(FakeRun(), fresh=True)["ok"] is True
    st = providers.codex_status(FakeRun(features="plugins x y"), fresh=True)
    assert st["ok"] is False and "shell" in st["why"]
    assert providers.codex_status(FakeRun(login="Not logged in"), fresh=True)["why"] == "Codex isn't signed in. Open Terminal and run: codex login"


def test_codex_chat_runs_locked_down_and_reads_only_the_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(fake_codex(tmp_path)))
    run = FakeRun(answer='{"choice": "c1"}')
    st = providers.codex_status(run, fresh=True)
    img = base64.b64encode(b"\xff\xd8jpeg").decode()
    text, usage = providers.codex_chat("SYSTEM", "USER", image_b64=img, schema={"type": "object"}, run=run, status=st)
    assert text == '{"choice": "c1"}' and usage["cost"] == 0.0
    call = run.calls[-1]
    argv = call["argv"]
    assert argv[argv.index("--sandbox") + 1] == "read-only" and "--skip-git-repo-check" in argv and "--ephemeral" in argv
    pairs = list(zip(argv, argv[1:]))
    assert ("--disable", "shell_tool") in pairs and ("--disable", "plugins") in pairs and 'web_search="disabled"' in argv
    assert argv.index("exec") > argv.index("shell_tool")  # switched off for the whole process
    assert "-i" in argv and "--output-schema" in argv and argv[-1] == "-"
    assert call["input"].startswith("SYSTEM") and "USER" in call["input"] and "Do not run commands" in call["input"]
    assert call["cwd"] and not os.path.exists(call["cwd"])  # an empty folder of its own, removed afterwards


def test_codex_chat_refuses_when_not_ready_and_on_errors(tmp_path, monkeypatch):
    with pytest.raises(providers.ProviderError, match="codex login"):
        providers.codex_chat("s", "u", status={"ok": False, "why": providers.sign_in_line("out")})
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(fake_codex(tmp_path)))
    run = FakeRun(exit=2)
    with pytest.raises(providers.ProviderError, match="stopped"):
        providers.codex_chat("s", "u", run=run, status=providers.codex_status(run, fresh=True))


def test_codex_chat_switches_off_the_users_tool_servers(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(fake_codex(tmp_path)))
    run = FakeRun(servers='[{"name": "github", "enabled": true}, {"name": "my_files-2"}]')
    providers.codex_chat("s", "u", run=run, status=providers.codex_status(run, fresh=True))
    argv = run.calls[-1]["argv"]
    pairs = list(zip(argv, argv[1:]))
    assert ("-c", "mcp_servers.github.enabled=false") in pairs and ("-c", "mcp_servers.my_files-2.enabled=false") in pairs
    assert argv.index("exec") > argv.index("mcp_servers.github.enabled=false")
    listed = next(c["argv"] for c in run.calls if c["argv"][-3:] == ["mcp", "list", "--json"])
    assert ("--disable", "plugins") in list(zip(listed, listed[1:]))  # listed as the real run sees them


@pytest.mark.parametrize("servers,code", [("not json", 0), ("[]", 1), ('[{"name": "a.b=true"}]', 0),
                                          ('[{"name": "x\\ny"}]', 0)])
def test_codex_chat_fails_closed_when_tool_servers_are_unclear(tmp_path, monkeypatch, servers, code):
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(fake_codex(tmp_path)))
    run = FakeRun(servers=servers, servers_exit=code)
    with pytest.raises(providers.ProviderError, match="tool server"):
        providers.codex_chat("s", "u", run=run, status=providers.codex_status(run, fresh=True))
    assert not any("exec" in c["argv"] and "-" == c["argv"][-1] for c in run.calls)  # nothing was sent


# ---------------------------------------------------------------- Gemini directly


class FakeClient:
    def __init__(self, text='{"found": true, "box_2d": [100, 200, 300, 400], "confidence": 0.9}', status=200):
        self.text, self.status, self.sent = text, status, []

    def post(self, url, json=None, headers=None):
        self.sent.append({"url": url, "json": json, "headers": headers})
        return httpx.Response(self.status, json={"candidates": [{"content": {"parts": [{"text": self.text}]}}],
                                                 "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 9}},
                              request=httpx.Request("POST", url))


def test_gemini_chat_calls_the_google_api_directly(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    c = FakeClient(text='{"a": 1}')
    text, usage = providers.gemini_chat("SYS", "USER", image_b64="AAAA", client=c)
    sent = c.sent[0]
    assert sent["url"].startswith("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash:generateContent")
    assert sent["headers"] == {"x-goog-api-key": "AIza-test"}
    assert sent["json"]["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert sent["json"]["contents"][0]["parts"][1] == {"inline_data": {"mime_type": "image/jpeg", "data": "AAAA"}}
    assert text == '{"a": 1}' and usage["prompt_tokens"] == 120


def test_gemini_rate_limit_is_a_plain_error(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    with pytest.raises(providers.ProviderError, match="free-tier limit"):
        providers.gemini_chat("s", "u", client=FakeClient(status=429))


def test_second_look_from_gemini_normalises_its_0_1000_box(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    c = FakeClient()
    monkeypatch.setattr(providers, "gemini_chat", lambda *a, **k: (c.text, {}))
    out = multimodal.chat_locate("click the blue button", "x" * 3000, [])
    assert out["found"] is True
    assert out["box"] == {"top": 0.1, "left": 0.2, "bottom": 0.3, "right": 0.4}
    assert out["centre"] == pytest.approx({"x": 0.3, "y": 0.2})


def test_provider_for_planning_and_second_look(monkeypatch):
    assert providers.for_purpose("plan") == ""
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    assert providers.for_purpose("plan") == "gemini" and providers.for_purpose("second_look") == "gemini"
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-x")
    assert providers.for_purpose("plan") == "openrouter"
    monkeypatch.setenv("SPACEDIVE_PLAN_PROVIDER", "gemini")
    assert providers.for_purpose("plan") == "gemini"


# ---------------------------------------------------------------- the hosted endpoints answered without a key


def test_zero_key_is_off_with_an_openrouter_key_in_local_mode_or_when_switched_off(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    assert providers.zero_key() == "gemini"
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-x")
    assert providers.zero_key() == ""
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setenv("SPACEDIVE_LOCAL", "1")
    assert providers.zero_key() == ""
    monkeypatch.delenv("SPACEDIVE_LOCAL")
    monkeypatch.setenv("SPACEDIVE_ZERO_KEY", "off")
    assert providers.zero_key() == ""


def test_chatgpt_plan_wins_over_gemini_for_text_and_decisions(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(fake_codex(tmp_path)))
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    monkeypatch.setattr(providers, "_run", FakeRun())
    assert providers.zero_key() == "chatgpt"
    assert providers.for_purpose("plan") == "gemini"  # planning and the second look: the free Gemini key


def test_systemone_answers_only_with_offered_ids(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    answers = iter(['{"operation": {"choice": "CLICK", "confidence": 0.8}, "click_target": {"choice": "99", "confidence": 0.9}}'])
    monkeypatch.setattr(providers, "gemini_chat", lambda *a, **k: (next(answers), {"prompt_tokens": 10}))
    body = {"state": {"screen": "x"}, "questions": {
        "operation": {"type": "choice", "criteria": {"CLICK": "click", "DONE": "done"}},
        "click_target": {"type": "choice", "criteria": {"1": "a", "2": "b"}}}}
    out = providers.systemone(body)
    assert out["answers"]["operation"]["choice"] == "CLICK" and "click_target" not in out["answers"]  # "99" was not offered
    assert out["model"] == "gemini:zero-key"


def test_activate_answers_a_full_jev_decision_through_the_hook(monkeypatch):
    from spacedive import config
    from spacedive.brain import policy

    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    seen = []

    def fake(system, user, **kw):
        seen.append(user)
        return ('{"operation": {"choice": "CLICK", "confidence": 0.9}, "click_target": {"choice": "1", "confidence": 0.9}, '
                '"click_kind": {"choice": "single", "confidence": 0.9}}', {})

    monkeypatch.setattr(providers, "gemini_chat", fake)
    assert providers.activate() == "gemini"
    monkeypatch.setattr(config, "TYPESAFE_URL", os.environ["TYPESAFE_URL"])
    monkeypatch.setattr(config, "TYPESAFE_API_KEY", os.environ["TYPESAFE_API_KEY"])
    assert os.environ["TYPESAFE_URL"].startswith("https://zero-key.spacedive.invalid/")
    st = {"app": "Mail", "title": "Inbox", "text": "", "actions": [
        {"id": "c1", "kind": "click", "label": "Send", "role": "AXButton", "node": 1}]}
    d = policy.choose(st, "send it", [], text_model=True)
    assert d["choice"] == "c1" and d["operation"] == "CLICK" and '"Send"' in seen[0]
    from spacedive.brain import llm

    assert llm.key() == providers.SENTINEL_KEY and llm.base() == providers.SENTINEL_BASE


def test_chat_completions_through_the_hook(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    monkeypatch.setattr(providers, "gemini_chat", lambda s, u, **k: ('{"route": "desktop"}', {"prompt_tokens": 5}))
    providers.activate()
    from spacedive.brain import llm

    assert llm.chat_json("route this", "open safari") == {"route": "desktop"}


# ---------------------------------------------------------------- doctor and onboarding list the alternatives


def rows(chatgpt="missing", gemini="missing"):
    return lambda: [{"id": "chatgpt", "status": chatgpt, "label": "ChatGPT plan (Codex CLI)", "detail": "", "fix": "Run: codex login"},
                    {"id": "gemini", "status": gemini, "label": "Gemini key (free tier)", "detail": "", "fix": "spacedive settings key gemini"}]


def test_doctor_lists_the_alternatives_and_a_ready_one_makes_the_key_optional():
    key = doctor.Check("key", "OpenRouter key", "missing", "No OpenRouter key found", "Get a key")
    extra = doctor.zero_key_checks(key, no_key=True, describe=rows(chatgpt="ok"))
    assert [c.label for c in extra] == ["Instead of a key: ChatGPT plan (Codex CLI)", "Instead of a key: Gemini key (free tier)"]
    assert key.status == "optional" and not key.required and "ChatGPT plan" in key.detail
    assert doctor.ready([key, *extra])


def test_doctor_without_any_key_names_all_three_ways():
    key = doctor.Check("key", "OpenRouter key", "missing", "No OpenRouter key found", "Get a key at https://openrouter.ai/keys")
    doctor.zero_key_checks(key, no_key=True, describe=rows())
    assert key.status == "missing" and "codex login" in key.fix and "Gemini" in key.fix and "spacedive demo" in key.fix
    text = doctor.render([key], "Terminal")
    assert "codex login" in text and "openrouter.ai/keys" in text


def test_doctor_with_a_working_key_just_lists_them():
    key = doctor.Check("key", "OpenRouter key", "ok", "sk-or-…1a2b: ok")
    extra = doctor.zero_key_checks(key, no_key=False, describe=rows(gemini="ok"))
    assert key.status == "ok" and [c.status for c in extra] == ["optional", "ok"]


def test_onboarding_starts_without_a_key_when_the_chatgpt_plan_is_ready(monkeypatch):
    from spacedive import apikey

    monkeypatch.setattr(apikey, "current", lambda **kw: (apikey.KeyStatus("missing", "No OpenRouter key found."), None))
    notes = []
    mac = setup.Mac(ask_key=Mock(side_effect=AssertionError("no key dialog")), notify=notes.append, speak=Mock(),
                    zero_key=rows(chatgpt="ok"), client=Mock())
    assert setup.ensure_key(mac) is True
    assert "ChatGPT plan" in notes[0]


def test_onboarding_dialog_names_the_alternatives(monkeypatch):
    from spacedive import apikey

    monkeypatch.setattr(apikey, "current", lambda **kw: (apikey.KeyStatus("missing", "No OpenRouter key found."), None))
    mac = setup.Mac(ask_key=Mock(return_value=None), notify=Mock(), speak=Mock(), zero_key=rows(), client=Mock(),
                    buddy_ok=lambda: False)
    assert setup.ensure_key(mac) is True  # "Start without a key": instant commands, one line says what to add
    shown = []
    monkeypatch.setattr(setup, "_osa", lambda script, timeout=600: shown.append(script) or subprocess.CompletedProcess([], 1, "", ""))
    setup.ask_key()
    assert "codex login" in shown[0] and "Gemini" in shown[0]




