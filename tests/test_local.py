"""Local only (SPACEDIVE_LOCAL=1): every model call goes to this Mac, everything else is refused. Fakes only:
no model server, no network, no microphone."""
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import httpx
import pytest

from spacedive import config, local
from spacedive.brain import llm, policy

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def local_on(monkeypatch):
    """Local mode on, hooks installed, the 'network' replaced by a recorder. Environment restored afterwards."""
    saved = dict(os.environ)
    os.environ["SPACEDIVE_LOCAL"] = "1"
    os.environ.pop("SPACEDIVE_LOCAL_WEB", None)
    os.environ.pop("SPACEDIVE_LOCAL_VISION_MODEL", None)
    os.environ["SPACEDIVE_LOCAL_API"] = "openai"  # an OpenAI-style server; Ollama's own API: tests/test_ollama_native.py
    local.activate()
    monkeypatch.setattr(config, "TYPESAFE_URL", local.systemone_url())
    monkeypatch.setattr(config, "TYPESAFE_API_KEY", "local")
    sent: list[httpx.Request] = []
    replies: list[str] = []  # contents the fake local model returns, in order; default {"route": "desktop"}

    def network(_client, request, *args, **kwargs):
        sent.append(request)
        body = json.loads(request.content or b"{}")
        content = replies.pop(0) if replies else json.dumps({"route": "desktop", "say": "ok", "calls": [], "answer": "a", "steps": []})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {"model": body.get("model")}},
                              request=request)

    real = local._originals["sync"]
    local._originals["sync"] = network
    llm._CLIENT = None
    yield {"sent": sent, "replies": replies}
    local._originals["sync"] = real
    local.uninstall()
    llm._CLIENT = None
    os.environ.clear()
    os.environ.update(saved)


# ------------------------------------------------------------------ the guard

@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/v1", "http://localhost:1234/v1/chat/completions", "http://[::1]:8080/x",
                                 "http://127.0.0.5/"])
def test_guard_lets_this_mac_through(local_on, url):
    local.guard(url)


@pytest.mark.parametrize("url", ["https://openrouter.ai/api/v1/systemone", "https://api.elevenlabs.io/v1/text-to-speech/x",
                                 "https://api.anthropic.com/v1/messages", "http://192.168.1.5:11434/v1", "http://localhost.evil.com/",
                                 "https://ollama.com/api/chat"])
def test_guard_blocks_everything_else(local_on, url):
    with pytest.raises(local.LocalOnlyError):
        local.guard(url)


def test_local_files_and_proxies(local_on):
    local.guard("file:///tmp/x.json")
    assert os.environ["NO_PROXY"].startswith("localhost,127.0.0.1,::1")


def test_guard_is_off_without_local_mode(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_LOCAL", raising=False)
    monkeypatch.delenv("AUTODO_LOCAL", raising=False)
    local.guard("https://openrouter.ai/api/v1")


def test_httpx_and_urllib_requests_to_the_internet_are_refused(local_on):
    with pytest.raises(local.LocalOnlyError):
        httpx.Client().get("https://openrouter.ai/api/v1/models")
    with pytest.raises(local.LocalOnlyError):
        httpx.post("https://api.elevenlabs.io/v1/text-to-speech/v", json={})
    with pytest.raises(local.LocalOnlyError):
        urllib.request.urlopen("https://example.com/", timeout=1)
    assert local_on["sent"] == []


def test_ollama_cloud_models_are_refused(local_on, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOCAL_MODEL", "gpt-oss:120b-cloud")
    with pytest.raises(local.LocalOnlyError, match="cloud"):
        local.text_model()
    monkeypatch.setenv("SPACEDIVE_LOCAL_MODEL", "gemma4:cloud")
    with pytest.raises(local.LocalOnlyError):
        local.text_model()


def test_a_remote_base_url_is_refused(local_on, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOCAL_BASE_URL", "https://my-gpu-box.example.com/v1")
    with pytest.raises(local.LocalOnlyError):
        local.chat_base()


# ------------------------------------------------------------------ every model call goes to this Mac

def test_every_text_model_call_goes_to_the_local_server(local_on):
    from spacedive import router
    from spacedive.brain import luna
    from spacedive.modes import draw, explain
    from spacedive.routes import script

    rep = local_on["replies"]
    assert router.decide("mach eine Notiz", {"desktop": "x", "apple": "y"}) == "desktop"   # router (llm.chat_json)
    script.fast_chat("write a script", {"app": "Music"})                                       # AppleScript writer
    draw.plan("Raum 8 auf 6", {}, [{"name": "walls_add", "inputSchema": {}}])                  # drawing planner
    rep.append("Kurz gesagt.")
    luna.route_generation("Fasse zusammen")                                                     # prose
    explain.ask_model("Wo ist Senden?", "Mail", "Neue E-Mail", [], "x" * 5000)                  # screen question
    sent = local_on["sent"]
    assert len(sent) == 5
    for r in sent:
        assert str(r.url) == "http://127.0.0.1:11434/v1/chat/completions"
        assert r.headers.get("authorization") in (None, "Bearer local")  # no real key, not even to localhost
        body = json.loads(r.content)
        assert body["model"] == "gemma4"
        assert "reasoning" not in body


def test_screen_question_without_a_vision_model_sends_no_screenshot(local_on):
    from spacedive.modes import explain

    explain.ask_model("Was ist das?", "Mail", "Inbox", [{"id": "e1", "role": "button", "label": "Senden"}], "x" * 5000)
    content = json.loads(local_on["sent"][0].content)["messages"][1]["content"]
    assert [c["type"] for c in content] == ["text"]


def test_screen_question_with_a_local_vision_model(local_on, monkeypatch):
    from spacedive.modes import explain

    monkeypatch.setenv("SPACEDIVE_LOCAL_VISION_MODEL", "gemma4:26b")
    explain.ask_model("Was ist das?", "Mail", "Inbox", [], "x" * 5000)
    body = json.loads(local_on["sent"][0].content)
    assert body["model"] == "gemma4:26b"
    assert [c["type"] for c in body["messages"][1]["content"]] == ["text", "image_url"]


def test_custom_local_model_and_server(local_on, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOCAL_MODEL", "qwen3.6:35b-mlx")
    monkeypatch.setenv("SPACEDIVE_LOCAL_BASE_URL", "http://localhost:1234/v1")
    llm.chat_json("sys", "hi")
    r = local_on["sent"][0]
    assert str(r.url) == "http://localhost:1234/v1/chat/completions" and json.loads(r.content)["model"] == "qwen3.6:35b-mlx"


def test_activation_points_settings_at_this_mac():
    env = {**os.environ, "SPACEDIVE_LOCAL": "1", "ELEVENLABS_API_KEY": "x", "TTS_ENGINE": "elevenlabs", "AUTODO_BATCH": "on"}
    code = ("from spacedive import config; import os; print(config.LOCAL, config.TYPESAFE_URL, config.TYPESAFE_API_KEY, "
            "os.environ['TTS_ENGINE'], os.environ['AUTODO_VISION'], os.environ['AUTODO_BATCH'])")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=ROOT, check=True).stdout.split()
    assert out == ["True", "http://127.0.0.1:11434/v1/systemone", "local", "say", "off", "off"]
    env.pop("SPACEDIVE_LOCAL")
    out = subprocess.run([sys.executable, "-c", code.replace(", os.environ['TTS_ENGINE'], os.environ['AUTODO_VISION'], os.environ['AUTODO_BATCH']", ""), "--local"],
                         env=env, capture_output=True, text=True, cwd=ROOT, check=True).stdout.split()
    assert out[:2] == ["True", "http://127.0.0.1:11434/v1/systemone"]


# ------------------------------------------------------------------ click decisions, answered locally

def desktop_screen():
    from spacedive.see.desktop import fingerprint

    state = {
        "app": "Notes", "pid": 1, "title": "Notes", "url": "Notes", "text": "Search",
        "actions": [
            {"id": "e1", "kind": "fill", "label": "Search", "role": "textfield", "value": "", "node": 10},
            {"id": "e3", "kind": "click", "label": "New Note", "role": "button", "value": "", "node": 20},
            {"id": "key:enter", "kind": "key", "label": "press enter", "key": "enter"},
        ],
        "marker": [1, "Notes", []], "page_key": [1, "Notes", []], "guards": {},
    }
    state["fingerprint"] = fingerprint(state)
    return state


def test_question_schema_limits_answers_to_the_offered_ids():
    s = local.question_schema({"operation": {"type": "choice", "criteria": {"CLICK": "c", "DONE": "d"}},
                               "addressed": {"type": "noul", "instructions": "?"}})
    assert s["properties"]["operation"]["properties"]["choice"]["enum"] == ["CLICK", "DONE"]
    assert s["required"] == ["operation", "addressed"]
    with pytest.raises(local.LocalDecisionError):
        local.question_schema({"target": {"type": "box"}})


def test_local_answers_pass_the_existing_validators():
    qs = {"op": {"type": "choice", "criteria": {"a": 1, "b": 2, "c": 3}}, "yes": {"type": "noul"}}
    ans = local.to_answers({"op": {"choice": "b", "confidence": 0.2}, "yes": {"probability": 0.9}}, qs)
    assert policy.validate_choice(ans["op"], qs["op"]["criteria"])["choice"] == "b"  # 0.2 < 1/3: lifted so b stays on top
    assert ans["yes"] == {"noul": 0.9, "confidence": 0.9}
    from fastloop.model import validate_choice as loop_validate

    assert loop_validate(ans["op"], qs["op"]["criteria"])["choice"] == "b"


def test_local_click_decision_end_to_end(local_on):
    def answer():
        return json.dumps({"operation": {"choice": "CLICK", "confidence": 0.9}, "click_target": {"choice": "2", "confidence": 0.8},
                           "type_text_target": {"choice": "1", "confidence": 0.5}, "press_key_target": {"choice": "enter", "confidence": 0.5},
                           "text_value": {"choice": "c0", "confidence": 0.5}})

    local_on["replies"].append(answer())
    d = policy.choose(desktop_screen(), "make a new note", [])
    assert d["choice"] == "e3" and d["operation"] == "CLICK" and d["confidence"] == 0.9
    assert d["model"] == "local:gemma4"
    (r,) = local_on["sent"]  # one request, to this Mac; the hosted Spacedive endpoint was never contacted
    assert str(r.url) == "http://127.0.0.1:11434/v1/chat/completions"
    body = json.loads(r.content)
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["click_target"]["properties"]["choice"]["enum"] == ["2"]  # only the clickable element
    assert set(schema["properties"]["operation"]["properties"]["choice"]["enum"]) == {"CLICK", "TYPE_TEXT", "PRESS_KEY", "DONE", "BLOCKED"}


def test_local_typed_text_is_selected_from_the_goal_never_generated(local_on):
    local_on["replies"].append(json.dumps({
        "operation": {"choice": "TYPE_TEXT", "confidence": 0.9}, "click_target": {"choice": "2", "confidence": 0.5},
        "type_text_target": {"choice": "1", "confidence": 0.9}, "press_key_target": {"choice": "enter", "confidence": 0.5},
        "text_value": {"choice": "c0", "confidence": 0.9}}))
    os.environ["TEXT_MODEL_API_KEY"] = "sk-would-generate"
    d = policy.choose(desktop_screen(), 'type "milk"', [])
    assert d["choice"] == "e1" and d["selected_text"] == "milk"
    assert "text_value" in json.loads(local_on["sent"][0].content)["response_format"]["json_schema"]["schema"]["properties"]


@pytest.mark.parametrize("bad", ['{"operation": {"choice": "CLICK", "confidence": 0.9}, "click_target": {"choice": "99", "confidence": 0.9}}',
                                 '{"operation": {"choice": "DELETE_ALL", "confidence": 1}}',
                                 'not json at all',
                                 '{"operation": {"choice": "CLICK", "confidence": 7}}'])
def test_an_invalid_local_answer_stops_and_says_so(local_on, bad):
    local_on["replies"].append(bad)
    with pytest.raises(local.LocalDecisionError, match="nothing was clicked"):
        policy.choose(desktop_screen(), "make a new note", [])


def test_jev_router_choice_is_answered_locally(local_on):
    from spacedive import router

    local_on["replies"].append(json.dumps({"route": {"choice": "apple", "confidence": 0.8}}))
    assert router.decide_jev("erinnere mich an Milch", {"desktop": "x", "apple": "y"}) == "apple"
    assert str(local_on["sent"][0].url).startswith("http://127.0.0.1:11434/")


def test_the_agent_reply_names_a_local_stop():
    from spacedive import main as jmain

    src = Path(jmain.__file__).read_text()
    assert "The local model was not sure. I stopped and clicked nothing." in src


# ------------------------------------------------------------------ speech out, speech in

def test_tts_falls_back_to_say(local_on, monkeypatch, tmp_path):
    from spacedive.voice import tts

    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    assert tts.Speaker(engine="elevenlabs").engine == "say"


def test_tts_keeps_elevenlabs_when_not_local(monkeypatch, tmp_path):
    from spacedive.voice import tts

    monkeypatch.delenv("SPACEDIVE_LOCAL", raising=False)
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(tts.Speaker, "_prewarm", lambda self: None)
    assert tts.Speaker(engine="elevenlabs").engine == "elevenlabs"


class FakeRecognizer:
    def __init__(self, on_device: bool):
        self.on_device = on_device

    def supportsOnDeviceRecognition(self):  # noqa: N802
        return self.on_device


class FakeRequest:
    on_device = None

    def setRequiresOnDeviceRecognition_(self, v):  # noqa: N802
        self.on_device = v


def test_speech_stays_on_device(local_on):
    from spacedive.voice.live_speech import keep_on_device

    req = FakeRequest()
    keep_on_device(FakeRecognizer(True), req)
    assert req.on_device is True
    with pytest.raises(RuntimeError, match="not listening"):
        keep_on_device(FakeRecognizer(False), FakeRequest())


def test_speech_is_unchanged_when_not_local(monkeypatch):
    from spacedive.voice.live_speech import keep_on_device

    monkeypatch.delenv("SPACEDIVE_LOCAL", raising=False)
    req = FakeRequest()
    keep_on_device(FakeRecognizer(False), req)
    assert req.on_device is None


# ------------------------------------------------------------------ routes and websites





def test_websites_need_the_web_switch(local_on, monkeypatch):
    from spacedive import main as jmain
    from spacedive.brain.brain import Plan

    plan = Plan(utterance="open youtube", action="open_website", args={"site": "youtube", "url": "https://www.youtube.com"},
                confidence=0.9, latency_ms=1)
    monkeypatch.setenv("SPACEDIVE_ROUTER", "0")
    assert "websites are off" in jmain.execute(plan, dry=False)


# ------------------------------------------------------------------ doctor

def test_doctor_shows_local_status():
    from spacedive import doctor

    st = {"enabled": True, "base": "http://127.0.0.1:11434/v1", "model": "gemma4", "vision_model": None, "web": False,
          "reachable": True, "models": ["gemma4:latest", "qwen3.6:35b-mlx"], "local_base": True}
    byid = {c.id: c for c in doctor.local_checks(st, True)}
    assert byid["local"].status == "ok" and byid["local_model"].status == "ok"
    assert byid["local_vision"].status == "optional" and byid["local_speech"].status == "ok"
    st.update(model="llama9:3b")
    assert {c.id: c for c in doctor.local_checks(st)}["local_model"].fix == "Run: ollama pull llama9:3b"
    st.update(reachable=False, models=[])
    byid = {c.id: c for c in doctor.local_checks(st, False)}
    assert byid["local"].status == "missing" and byid["local_speech"].status == "missing"
    assert doctor.local_checks({**st, "enabled": False})[0].status == "optional"


def test_doctor_status_only_reads(local_on):
    calls = []

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": "gemma4:latest"}]}

    st = local.status(get=lambda url: calls.append(url) or R())
    assert calls == ["http://127.0.0.1:11434/v1/models"] and st["reachable"] and local.has_model("gemma4", st["models"])


def test_models_on_disk(tmp_path):
    lib = tmp_path / "manifests" / "registry.ollama.ai" / "library" / "gemma4"
    lib.mkdir(parents=True)
    (lib / "latest").write_text("{}")
    assert local.ollama_models_on_disk(tmp_path) == ["gemma4:latest"]
    assert local.ollama_models_on_disk(tmp_path / "nothing") == []
