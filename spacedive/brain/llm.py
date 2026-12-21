"""One small helper for the fast text model (OpenRouter): ask for JSON, get a dict."""
from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx

from spacedive import local

# gpt-6-luna with reasoning off: ~0.5-2 s. gemini-3.8-flash reasons on every call (cannot be turned off on
# OpenRouter): 2.0-2.4 s even for a one-word router answer. Measured 14 Dec 2026 (scripts/bench_latency.py).
MODEL = os.environ.get("SPACEDIVE_FAST_MODEL", "openai/gpt-6-luna")
REASONING = os.environ.get("SPACEDIVE_FAST_REASONING", "none")  # none | minimal | low | off (= send nothing)
BASE = os.environ.get("TEXT_MODEL_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")


def check_base(url: str) -> str:
    """A key is only ever sent over https, or to a server on this Mac; never to an address carrying user:password."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise RuntimeError("The model address must not contain a user name or password.")
    if parts.scheme != "https" and not local.is_local_url(url):
        raise RuntimeError("Use an https address or a server on this Mac for the model.")
    return url


def base() -> str:
    """The chat server: OpenRouter, the local server in local mode, or the zero-key provider (spacedive/brain/providers.py)."""
    if local.enabled():
        return local.chat_base()
    from spacedive.brain import providers

    return providers.SENTINEL_BASE if providers.active() else check_base(BASE)


def pick_model(name: str | None = None) -> str:
    """The model to ask: the given one (or the fast default); in local mode always the local model."""
    return local.text_model() if local.enabled() else (name or MODEL)


def key() -> str:
    if local.enabled():
        return "local"  # the local server needs none; a real key is never sent
    k = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("LUNA_API_KEY") or ""
    if not k:
        from spacedive.brain import providers

        if providers.active():
            return providers.SENTINEL_KEY  # answered on this Mac by the ChatGPT plan or the Gemini key
    if not k:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    return k


def parse_json(text: str) -> dict[str, Any]:
    """First JSON object in the text. Some fast models (gpt-6-luna, reasoning off) repeat the object; take the first."""
    i = (text or "").find("{")
    if i < 0:
        raise ValueError("model returned no JSON")
    try:
        out, _ = json.JSONDecoder().raw_decode(text[i:])
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise ValueError("model returned no JSON") from None
        out = json.loads(m.group(0))
    if not isinstance(out, dict):
        raise ValueError("model returned no JSON object")
    return out


def chat_json(system: str, user: Any, *, model: str | None = None, max_tokens: int = 1500,
              client: httpx.Client | None = None) -> dict[str, Any]:
    body = {
        "model": pick_model(model),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user if isinstance(user, str) else json.dumps(user, ensure_ascii=False)}],
        "temperature": 0, "max_tokens": max_tokens, "response_format": {"type": "json_object"},
    }
    reasoning = body_reasoning(body["model"])
    if reasoning:
        body["reasoning"] = reasoning
    if not local.enabled() and body["model"] != MODEL:
        body["provider"] = {"sort": "latency"}  # another model than the default: its fastest host right now
    from spacedive.brain import http_retry

    url, auth = f"{base()}/chat/completions", {"Authorization": f"Bearer {key()}"}
    c = client or shared_client()
    r = http_retry.send(lambda: c.post(url, headers=auth, json=body))  # a 502/429 hiccup is tried again; no timeout
    r.raise_for_status()
    return parse_json(answer_text(r.json()))


def answer_text(data: dict[str, Any]) -> str:
    """The answer's text. Raises ValueError for a cut-off (finish_reason "length") or refused answer: never acted on."""
    try:
        choice = data["choices"][0]
    except (KeyError, IndexError, TypeError):
        raise ValueError("model returned no answer; nothing executed") from None
    message = choice.get("message") or {}
    if choice.get("finish_reason") == "length" or message.get("refusal"):
        raise ValueError("model answer cut off or refused; nothing executed")
    return message.get("content") or ""


def body_reasoning(model: str) -> dict[str, str] | None:
    """Reasoning off for the default fast model (env SPACEDIVE_FAST_REASONING); other models get nothing sent."""
    if local.enabled() or REASONING == "off" or (model != MODEL and "gpt-6-luna" not in model):
        return None
    return {"effort": REASONING}


_CLIENT: httpx.Client | None = None


# A model call that has not answered after HEDGE_S is sent once more and the first answer wins. OpenRouter now and
# then holds a call for ~10 s (seen 21 Dec 2026: the router took 10-11 s twice in a row, then 0.5 s again); a second
# copy of the same request almost always comes back in under a second. Costs a second call only when the first stalls.
# SPACEDIVE_HEDGE_S=0 turns it off.
HEDGE_S = float(os.environ.get("SPACEDIVE_HEDGE_S", "0.9") or 0)  # a route normally answers in 0.5-0.9 s


def hedge_after(body: Any) -> float:
    """Seconds before a second copy is sent: HEDGE_S for short answers (a route, a choice: normally ~0.5 s), twice that
    for longer ones (a spoken answer about the screen normally takes ~1-1.5 s), so a healthy call is never sent twice."""
    try:
        n = int((body or {}).get("max_tokens") or 0)
    except (AttributeError, TypeError, ValueError):
        n = 0
    return HEDGE_S if 0 < n <= 400 else HEDGE_S * 2


# The second copy goes to another model on another host: when OpenRouter's host for the first model stalls, a copy of
# the same request to the same host stalls with it (seen 21 Dec 2026: both copies took 13-18 s).
# The backup: gpt-6-luna (sees pictures too); when the stalled call was luna itself, gemini-3.5-flash-lite.
HEDGE_MODEL = os.environ.get("SPACEDIVE_HEDGE_MODEL", "openai/gpt-6-luna")
HEDGE_VISION_MODEL = os.environ.get("SPACEDIVE_HEDGE_VISION_MODEL", "openai/gpt-6-luna")


def _has_image(body: dict) -> bool:
    return any(isinstance(m.get("content"), list) and any(isinstance(c, dict) and c.get("type") == "image_url"
                                                          for c in m["content"]) for m in body.get("messages") or [])


def hedge_body(body: Any) -> Any:
    """The request body for the second copy: another model (one that sees when there is a picture), fastest host."""
    if not isinstance(body, dict) or not HEDGE_MODEL or body.get("stream"):
        return body
    model = HEDGE_VISION_MODEL if _has_image(body) else HEDGE_MODEL
    if model == body.get("model"):
        model = "google/gemini-3.5-flash-lite"
    out = {**body, "model": model, "provider": {"sort": "latency"}}
    out.pop("reasoning", None)
    if model.startswith("google/"):
        out["reasoning"] = {"effort": "minimal", "exclude": True}
    elif "gpt-6-luna" in model:
        out["reasoning"] = {"effort": "none"}
    return out


class _HedgedClient(httpx.Client):
    """httpx.Client whose non-streamed chat requests to a remote server are hedged (see HEDGE_S)."""

    def post(self, url: Any, *args: Any, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
        u = str(url)
        if HEDGE_S <= 0 or not u.endswith("/chat/completions") or local.is_local_url(u):
            return super().post(url, *args, **kwargs)
        import concurrent.futures as cf

        wait = hedge_after(kwargs.get("json"))
        pool = cf.ThreadPoolExecutor(max_workers=2, thread_name_prefix="hedge")
        send = lambda: super(_HedgedClient, self).post(url, *args, **kwargs)  # noqa: E731
        first = pool.submit(send)
        done, _ = cf.wait([first], timeout=wait)
        if done:
            pool.shutdown(wait=False)
            return first.result()
        print(f"  ⏱ model slow after {wait:g} s: asked again, the first answer wins", flush=True)
        second = dict(kwargs)
        second["json"] = hedge_body(kwargs.get("json"))
        futures = [first, pool.submit(lambda: super(_HedgedClient, self).post(url, *args, **second))]
        pool.shutdown(wait=False)
        error: BaseException | None = None
        for f in cf.as_completed(futures):
            try:
                r = f.result()
            except Exception as e:  # noqa: BLE001  (the other copy may still answer)
                error = e
                continue
            if r.status_code < 500 or all(g.done() for g in futures):
                return r
        assert error is not None
        raise error


def shared_client() -> httpx.Client:
    """One kept-alive connection to OpenRouter: no new TLS handshake per spoken command."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = _HedgedClient(timeout=60, limits=httpx.Limits(keepalive_expiry=30.0))  # warmed on the talk key
    return _CLIENT
