"""Model answers: cut-off/refused never acted on, Gemini thoughts dropped, retries, https only, Codex killed on Stop."""
from __future__ import annotations

import sys
import threading
import time

import httpx
import pytest

from spacedive import control
from spacedive.brain import llm, providers


class FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def post(self, url, headers=None, json=None):
        self.calls += 1
        code, data = self.responses[min(self.calls, len(self.responses)) - 1]
        return httpx.Response(code, json=data, request=httpx.Request("POST", url))


def _answer(content, finish="stop", refusal=None):
    return {"choices": [{"finish_reason": finish, "message": {"content": content, "refusal": refusal}}]}


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.setattr(llm.local, "enabled", lambda: False)
    monkeypatch.setattr(llm, "base", lambda: "https://openrouter.ai/api/v1")
    monkeypatch.setattr(llm, "key", lambda: "k")
    monkeypatch.setattr(time, "sleep", lambda s: None)


def test_chat_json_rejects_length(remote):
    with pytest.raises(ValueError, match="cut off"):
        llm.chat_json("s", "u", client=FakeClient((200, _answer('{"a": 1', finish="length"))))
    with pytest.raises(ValueError, match="refused"):
        llm.chat_json("s", "u", client=FakeClient((200, _answer("", refusal="no"))))
    assert llm.chat_json("s", "u", client=FakeClient((200, _answer('{"a": 1}')))) == {"a": 1}


def test_chat_json_retries_502_once(remote):
    c = FakeClient((502, {}), (200, _answer('{"ok": true}')))
    assert llm.chat_json("s", "u", client=c) == {"ok": True} and c.calls == 2


def test_evaluate_retries_502_once(monkeypatch):
    from spacedive.brain import brain as brain_mod

    b = brain_mod.Brain.__new__(brain_mod.Brain)
    b.model = "m"
    c = FakeClient((502, {}), (200, {"answers": {}}))
    b.http = c
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(brain_mod.config, "TYPESAFE_URL", "https://openrouter.ai/api/v1/systemone")
    monkeypatch.setattr(providers, "no_model", lambda: False)
    monkeypatch.setattr(brain_mod.actions, "installed_apps", lambda: [])
    monkeypatch.setattr(b, "_questions", lambda cands, apps: {}, raising=False)
    seen = {}
    monkeypatch.setattr(b, "_to_plan", lambda u, ans, cands, ms: seen.setdefault("plan", ans), raising=False)
    from spacedive.brain import settle

    monkeypatch.setattr(settle, "settle", lambda plan, front=None: plan)
    assert b.evaluate("open notes", front="Finder") == {} and c.calls == 2


def test_gemini_skips_thought_parts(monkeypatch):
    monkeypatch.setattr(providers, "gemini_key", lambda: "g")
    data = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": "thinking about it", "thought": True}, {"text": '{"x": 1}'}]}}]}
    text, _ = providers.gemini_chat("s", "u", client=FakeClient((200, data)))
    assert text == '{"x": 1}'
    data["candidates"][0]["finishReason"] = "MAX_TOKENS"
    with pytest.raises(providers.ProviderError, match="cut off"):
        providers.gemini_chat("s", "u", client=FakeClient((200, data)))


def test_http_remote_base_refused(monkeypatch):
    with pytest.raises(RuntimeError, match="https"):
        llm.check_base("http://models.example.com/v1")
    with pytest.raises(RuntimeError, match="user name"):
        llm.check_base("https://me:secret@openrouter.ai/api/v1")
    assert llm.check_base("http://127.0.0.1:11434/v1")
    assert llm.check_base("https://openrouter.ai/api/v1")
    from spacedive.brain import policy

    with pytest.raises(RuntimeError, match="https"):
        policy.post_json("http://models.example.com/v1/systemone", "k", {})


def test_codex_run_killed_on_stop(monkeypatch):
    monkeypatch.setattr(providers, "child_env", lambda codex: None)
    assert providers.stop_live in control.on_stop
    t0 = time.monotonic()
    timer = threading.Timer(0.3, providers.stop_live)  # Stop pressed (cancel_task runs the on_stop hooks)
    timer.start()
    r = providers._run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=60)
    assert r is None and time.monotonic() - t0 < 3
    assert not providers._LIVE


def test_codex_run_stops_when_task_cancelled(monkeypatch):
    monkeypatch.setattr(providers, "child_env", lambda codex: None)
    flag = {"on": False}
    monkeypatch.setattr(providers, "_cancelled", lambda: flag["on"])
    threading.Timer(0.3, lambda: flag.update(on=True)).start()
    t0 = time.monotonic()
    assert providers._run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=60) is None
    assert time.monotonic() - t0 < 3


def test_run_returns_output(monkeypatch):
    monkeypatch.setattr(providers, "child_env", lambda codex: None)
    r = providers._run([sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"], input="hi", timeout=10)
    assert r.returncode == 0 and r.stdout.strip() == "HI"


def test_local_chat_error_body_in_message(monkeypatch):
    from spacedive import local

    class C:
        def post(self, url, json=None):
            return httpx.Response(500, text="the reply could not be parsed at line 1" + " x" * 300, request=httpx.Request("POST", url))

    monkeypatch.setattr(local, "guard", lambda url: None)
    with pytest.raises(RuntimeError) as e:
        local.chat([{"role": "user", "content": "hi"}], model="m", client=C())
    assert "could not be parsed" in str(e.value) and len(str(e.value)) < 400
