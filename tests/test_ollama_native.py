"""Local mode on Ollama: calls go to its own /api/chat, so num_ctx (sized to the prompt) and keep_alive take effect.
LM Studio and llama.cpp keep /v1/chat/completions; a server without /api/chat falls back. All HTTP is faked."""
import json
import os

import httpx
import pytest

from spacedive import local
from spacedive.brain import llm, ollama


class Server:
    """A fake local model server. kind: "ollama", "lmstudio" (no /api/version), "old-ollama" (no /api/chat)."""

    def __init__(self, kind="ollama"):
        self.kind = kind
        self.sent: list[httpx.Request] = []
        self.timeouts: list[dict] = []
        self.content = json.dumps({"ok": True})
        self.done_reason = "stop"
        self.chat_status = 200

    def __call__(self, _client, request, *args, **kwargs):
        self.sent.append(request)
        self.timeouts.append(request.extensions.get("timeout") or {})
        path = request.url.path
        if path == "/api/version":
            if self.kind == "lmstudio":
                return httpx.Response(404, text="Unexpected endpoint", request=request)
            return httpx.Response(200, json={"version": "0.13.1"}, request=request)
        if path == "/api/chat":
            if self.kind == "old-ollama":
                return httpx.Response(404, text="404 page not found", request=request)
            if self.chat_status != 200:
                return httpx.Response(self.chat_status, json={"error": "model 'x' not found"}, request=request)
            body = json.loads(request.content)
            return httpx.Response(200, json={"model": body["model"], "message": {"role": "assistant", "content": self.content},
                                             "done": True, "done_reason": self.done_reason,
                                             "prompt_eval_count": 120, "eval_count": 9}, request=request)
        if path.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [{"message": {"content": self.content}, "finish_reason": "stop"}]},
                                  request=request)
        return httpx.Response(404, request=request)

    def paths(self):
        return [r.url.path for r in self.sent]

    def chat_bodies(self):
        return [json.loads(r.content) for r in self.sent if r.url.path == "/api/chat"]


@pytest.fixture
def server():
    saved = dict(os.environ)
    os.environ["SPACEDIVE_LOCAL"] = "1"
    for k in ("SPACEDIVE_LOCAL_BASE_URL", "SPACEDIVE_LOCAL_API", "SPACEDIVE_LOCAL_KEEP_ALIVE", "SPACEDIVE_LOCAL_MAX_CTX"):
        os.environ.pop(k, None)
    local.activate()
    fake = Server()
    real = local._originals["sync"]
    local._originals["sync"] = fake
    llm._CLIENT = None
    ollama.reset()
    yield fake
    local._originals["sync"] = real
    local.uninstall()
    llm._CLIENT = None
    ollama.reset()
    os.environ.clear()
    os.environ.update(saved)


def test_chat_json_goes_to_api_chat_with_context_and_keep_alive(server):
    out = llm.chat_json("Answer JSON.", {"q": "hello"}, max_tokens=300)
    assert out == {"ok": True}
    assert server.paths() == ["/api/version", "/api/chat"]
    body = server.chat_bodies()[0]
    assert body["model"] == local.text_model()
    assert body["stream"] is False
    assert body["keep_alive"] == "30m"
    assert body["format"] == "json"
    assert body["options"]["num_ctx"] == 4096
    assert body["options"]["num_predict"] == 300
    assert body["options"]["temperature"] == 0
    assert body["messages"][0] == {"role": "system", "content": "Answer JSON."}
    assert "authorization" not in {k.lower() for k in server.sent[-1].headers}


def test_the_version_check_is_asked_once(server):
    llm.chat_json("s", "a")
    llm.chat_json("s", "b")
    assert server.paths().count("/api/version") == 1
    assert server.paths().count("/api/chat") == 2


def test_local_chat_schema_becomes_format(server):
    schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    server.content = json.dumps({"a": "x"})
    content, usage = local.chat([{"role": "user", "content": "hi"}], schema=schema)
    assert json.loads(content) == {"a": "x"}
    assert usage == {"prompt_tokens": 120, "completion_tokens": 9, "total_tokens": 129}
    assert server.chat_bodies()[0]["format"] == schema


def test_context_grows_with_the_prompt_and_never_shrinks(server):
    llm.chat_json("s", "x" * 30000, max_tokens=500)  # ~10k tokens -> 16384
    assert server.chat_bodies()[-1]["options"]["num_ctx"] == 16384
    llm.chat_json("s", "short", max_tokens=100)        # a smaller size would reload the model
    assert server.chat_bodies()[-1]["options"]["num_ctx"] == 16384


def test_context_is_capped(server):
    os.environ["SPACEDIVE_LOCAL_MAX_CTX"] = "8192"
    llm.chat_json("s", "y" * 200000)
    assert server.chat_bodies()[-1]["options"]["num_ctx"] == 8192


def test_keep_alive_setting(server):
    os.environ["SPACEDIVE_LOCAL_KEEP_ALIVE"] = "2h"
    llm.chat_json("s", "a")
    assert server.chat_bodies()[-1]["keep_alive"] == "2h"


def test_screenshots_go_as_images(server):
    body = {"model": "gemma4", "max_tokens": 200, "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": [{"type": "text", "text": "where?"},
                                                      {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]}]}
    r = httpx.Client().post(local.chat_base() + "/chat/completions", json=body)
    assert r.json()["choices"][0]["message"]["content"] == server.content
    msg = server.chat_bodies()[0]["messages"][0]
    assert msg == {"role": "user", "content": "where?", "images": ["QUJD"]}
    assert server.chat_bodies()[0]["options"]["num_ctx"] == 4096


def test_an_image_by_address_keeps_the_openai_path(server):
    body = {"model": "gemma4", "messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "http://127.0.0.1/x.png"}}]}]}
    httpx.Client().post(local.chat_base() + "/chat/completions", json=body)
    assert server.paths()[-1] == "/v1/chat/completions"


def test_a_cut_off_answer_is_still_refused(server):
    server.done_reason = "length"
    with pytest.raises(ValueError):
        llm.chat_json("s", "a")


def test_an_error_is_passed_on(server):
    server.chat_status = 404 if False else 500
    with pytest.raises(httpx.HTTPStatusError):
        llm.chat_json("s", "a")


def test_a_cold_load_gets_a_long_read_timeout(server):
    llm.chat_json("s", "a")
    i = server.paths().index("/api/chat")
    assert server.timeouts[i]["read"] >= 300


def test_lm_studio_keeps_the_openai_path(server):
    server.kind = "lmstudio"
    os.environ["SPACEDIVE_LOCAL_BASE_URL"] = "http://127.0.0.1:1234/v1"
    assert llm.chat_json("s", "a") == {"ok": True}
    assert server.paths() == ["/api/version", "/v1/chat/completions"]
    llm.chat_json("s", "b")
    assert server.paths().count("/api/version") == 1  # remembered


def test_a_server_without_api_chat_falls_back_and_remembers(server):
    server.kind = "old-ollama"
    assert llm.chat_json("s", "a") == {"ok": True}
    assert server.paths() == ["/api/version", "/api/chat", "/v1/chat/completions"]
    llm.chat_json("s", "b")
    assert server.paths()[3:] == ["/v1/chat/completions"]


def test_openai_setting_turns_it_off(server):
    os.environ["SPACEDIVE_LOCAL_API"] = "openai"
    llm.chat_json("s", "a")
    assert server.paths() == ["/v1/chat/completions"]


def test_streamed_requests_keep_the_openai_path(server):
    with httpx.Client().stream("POST", local.chat_base() + "/chat/completions",
                               json={"model": "gemma4", "stream": True, "messages": [{"role": "user", "content": "x"}]}) as r:
        r.read()
    assert server.paths() == ["/v1/chat/completions"]


def test_nothing_answering_is_not_remembered():
    ollama.reset()
    calls = []

    def send(rq):
        calls.append(rq.url.path)
        raise httpx.ConnectError("refused", request=rq)

    assert ollama.is_ollama("http://127.0.0.1:11434", send) is False
    assert ollama.is_ollama("http://127.0.0.1:11434", send) is False
    assert calls == ["/api/version", "/api/version"]  # asked again: Ollama may start any moment
    ollama.reset()


def test_root_of():
    assert ollama.root_of("http://127.0.0.1:11434/v1/chat/completions") == "http://127.0.0.1:11434"
    assert ollama.root_of("http://localhost:8080/chat/completions") == "http://localhost:8080"


def test_tool_calls_stay_openai_style():
    ollama.reset()
    assert ollama.native_body({"model": "m", "tools": [{}], "messages": []}, "r") is None
    assert ollama.native_body({"model": "m", "messages": [{"role": "tool", "content": "x"}]}, "r") is None
