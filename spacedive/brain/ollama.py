"""Ollama's own chat API for local mode.

Ollama's OpenAI-style endpoint (/v1/chat/completions) ignores `num_ctx` and `keep_alive`: every prompt is cut to the
server's default context (often 2048-4096 tokens, so a long screen read loses its end) and the model is unloaded after
5 minutes (the next command waits for a cold load). Its own endpoint (/api/chat) takes both.

`bridge()` turns one OpenAI-style chat request into an /api/chat call and the answer back into the OpenAI shape, so
every caller (llm.chat_json, local.chat, policy, explain, vision, …) keeps reading `choices[0].message.content`.
It is used by local.install()'s request hook, so it only ever runs in local mode, on a server on this Mac.

* Only when the server is Ollama (GET /api/version answers {"version": …}); LM Studio and llama.cpp keep /v1.
* /api/chat missing (404/405/501): the server is remembered as OpenAI-style and the original request is sent.
* Streamed requests, tool calls and images given by address (not inline) keep the /v1 path.
* num_ctx is sized to the prompt (a power of two, 4096..SPACEDIVE_LOCAL_MAX_CTX) and never shrinks for a model, since
  each new size makes Ollama reload the model.
* SPACEDIVE_LOCAL_API=openai turns this off; =native skips the version check.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from typing import Any, Callable

import httpx

KEEP_ALIVE = "30m"
MIN_CTX = 4096
MAX_CTX = 32768
CHARS_PER_TOKEN = 3.0     # cautious: JSON and German text run below 4 chars a token
IMAGE_TOKENS = 1024       # one screenshot, cautious for the small vision models
MARGIN_TOKENS = 256       # chat template and role tokens
READ_TIMEOUT_S = 300.0    # a cold load of a 7 GB model can take minutes on the first call
PROBE_TIMEOUT_S = 0.5
PROBE_TTL_S = 600.0
NO_CHAT = (404, 405, 501)

_lock = threading.Lock()
_kind: dict[str, tuple[float, bool]] = {}   # server root -> (when, is Ollama with /api/chat)
_ctx: dict[tuple[str, str], int] = {}       # (root, model) -> largest num_ctx sent


def reset() -> None:
    """Tests: forget what was learned about servers and context sizes."""
    with _lock:
        _kind.clear()
        _ctx.clear()


def mode() -> str:
    v = (os.environ.get("SPACEDIVE_LOCAL_API") or "auto").strip().lower()
    return v if v in ("auto", "native", "openai") else "auto"


def keep_alive() -> str:
    return (os.environ.get("SPACEDIVE_LOCAL_KEEP_ALIVE") or KEEP_ALIVE).strip() or KEEP_ALIVE


def max_ctx() -> int:
    try:
        v = int(os.environ.get("SPACEDIVE_LOCAL_MAX_CTX") or MAX_CTX)
    except ValueError:
        return MAX_CTX
    return max(MIN_CTX, min(v, 262144))


def root_of(url: str | httpx.URL) -> str:
    """http://127.0.0.1:11434/v1/chat/completions -> http://127.0.0.1:11434"""
    u = httpx.URL(str(url))
    path = u.path
    for tail in ("/chat/completions", "/v1"):
        if path.endswith(tail):
            path = path[: -len(tail)]
    return str(u.copy_with(path=path or "/", query=None)).rstrip("/")


def remember(root: str, native: bool) -> None:
    with _lock:
        _kind[root] = (time.monotonic(), native)


def is_ollama(root: str, send: Callable[[httpx.Request], httpx.Response]) -> bool:
    """Is the server at `root` Ollama? Asked once (GET /api/version, 0.5 s) and remembered for 10 minutes."""
    m = mode()
    if m != "auto":
        return m == "native"
    with _lock:
        hit = _kind.get(root)
    if hit and time.monotonic() - hit[0] < PROBE_TTL_S:
        return hit[1]
    found = False
    try:
        t = PROBE_TIMEOUT_S
        r = send(httpx.Request("GET", root + "/api/version",
                               extensions={"timeout": {"connect": t, "read": t, "write": t, "pool": t}}))
        if r.status_code == 200:
            r.read()
            data = r.json()
            found = isinstance(data, dict) and isinstance(data.get("version"), str) and "choices" not in data
    except (httpx.TransportError, OSError):  # nothing answers (yet): ask again next time
        return False
    except Exception:  # noqa: BLE001  (an answer that is not Ollama's): use the OpenAI-style path
        found = False
    remember(root, found)
    return found


# ------------------------------------------------------------------ request and answer

def _messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """OpenAI messages -> Ollama messages (images as bare base64 in "images"). None when one can't be carried."""
    out: list[dict[str, Any]] = []
    for msg in messages or []:
        if not isinstance(msg, dict) or msg.get("tool_calls") or msg.get("role") == "tool":
            return None
        content = msg.get("content")
        item: dict[str, Any] = {"role": msg.get("role") or "user"}
        if isinstance(content, list):
            texts, images = [], []
            for part in content:
                kind = (part or {}).get("type")
                if kind == "text":
                    texts.append(str(part.get("text") or ""))
                elif kind == "image_url":
                    url = str(((part.get("image_url") or {}) if isinstance(part.get("image_url"), dict)
                               else {"url": part.get("image_url")}).get("url") or "")
                    head, sep, data = url.partition(",")
                    if not (url.startswith("data:") and sep and ";base64" in head and data):
                        return None  # an image by address: Ollama can't fetch it
                    images.append(data)
                else:
                    return None
            item["content"] = "\n".join(texts)
            if images:
                item["images"] = images
        else:
            item["content"] = "" if content is None else str(content)
        out.append(item)
    return out


def prompt_tokens(messages: list[dict[str, Any]]) -> int:
    chars = sum(len(m.get("content") or "") for m in messages)
    images = sum(len(m.get("images") or []) for m in messages)
    return math.ceil(chars / CHARS_PER_TOKEN) + images * IMAGE_TOKENS + MARGIN_TOKENS


def context_for(root: str, model: str, needed: int) -> int:
    """The smallest power of two that holds `needed` tokens (4096..max), never below what this model last got."""
    top = max_ctx()
    size = MIN_CTX
    while size < needed and size < top:
        size *= 2
    size = min(size, top)
    with _lock:
        size = max(size, _ctx.get((root, model), 0))
        _ctx[(root, model)] = size
    return size


def native_body(body: dict[str, Any], root: str) -> dict[str, Any] | None:
    """The /api/chat body for an OpenAI-style body, or None when it has to stay OpenAI-style."""
    if body.get("stream") or body.get("tools") or body.get("functions") or body.get("n", 1) != 1:
        return None
    msgs = _messages(body.get("messages") or [])
    if msgs is None:
        return None
    model = str(body.get("model") or "")
    max_tokens = body.get("max_tokens") or body.get("max_completion_tokens")
    options: dict[str, Any] = {}
    for src, dst in (("temperature", "temperature"), ("top_p", "top_p"), ("seed", "seed"), ("stop", "stop")):
        if body.get(src) is not None:
            options[dst] = body[src]
    if isinstance(max_tokens, int) and max_tokens > 0:
        options["num_predict"] = max_tokens
    options["num_ctx"] = context_for(root, model, prompt_tokens(msgs) + (max_tokens if isinstance(max_tokens, int) else 1024))
    out: dict[str, Any] = {"model": model, "messages": msgs, "stream": False, "keep_alive": keep_alive(), "options": options}
    fmt = body.get("response_format") or {}
    if fmt.get("type") == "json_schema":
        schema = (fmt.get("json_schema") or {}).get("schema")
        out["format"] = schema if isinstance(schema, dict) else "json"
    elif fmt.get("type") == "json_object":
        out["format"] = "json"
    return out


def openai_answer(data: dict[str, Any], model: str) -> dict[str, Any]:
    """An /api/chat answer in the OpenAI shape: choices[0].message.content, finish_reason, usage."""
    msg = data.get("message") or {}
    done = data.get("done_reason") or "stop"
    prompt, made = int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0)
    return {"id": "ollama", "object": "chat.completion", "model": data.get("model") or model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": msg.get("content") or ""},
                         "finish_reason": "length" if done == "length" else "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": made, "total_tokens": prompt + made}}


def _with_read_timeout(request: httpx.Request) -> dict[str, Any]:
    t = dict(request.extensions.get("timeout") or {})
    t["read"] = max(float(t.get("read") or 0), READ_TIMEOUT_S)
    return {**request.extensions, "timeout": t}


def bridge(request: httpx.Request, send: Callable[[httpx.Request], httpx.Response]) -> httpx.Response | None:
    """Answer an OpenAI-style chat request through Ollama's /api/chat. None: send the original request instead.

    `send` sends one request on the caller's own client (the original, unhooked send)."""
    if mode() == "openai" or request.method != "POST" or not request.url.path.endswith("/chat/completions"):
        return None
    root = root_of(request.url)
    try:
        body = json.loads(request.content or b"{}")
    except ValueError:
        return None
    if not isinstance(body, dict) or not is_ollama(root, send):
        return None
    native = native_body(body, root)
    if native is None:
        return None
    headers = {k: v for k, v in request.headers.items() if k.lower() not in ("content-length", "authorization", "host")}
    call = httpx.Request("POST", root + "/api/chat", headers=headers, json=native, extensions=_with_read_timeout(request))
    r = send(call)
    if r.status_code in NO_CHAT:
        remember(root, False)  # an older or different server: OpenAI-style from now on
        return None
    r.read()
    if r.is_error:
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": r.headers.get("content-type", "text/plain")},
                              request=request)
    try:
        data = r.json()
    except ValueError:
        return httpx.Response(502, text="Ollama sent an answer that is not JSON.", request=request)
    if isinstance(data, dict) and data.get("error"):
        return httpx.Response(500, json={"error": {"message": str(data["error"])}}, request=request)
    return httpx.Response(200, json=openai_answer(data if isinstance(data, dict) else {}, native["model"]), request=request)
