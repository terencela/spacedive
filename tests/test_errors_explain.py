"""apikey.explain: a failed model request in one plain sentence (DE/EN), at most once a minute. No network."""
from __future__ import annotations

import httpx
import pytest

from spacedive import apikey


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(apikey, "_said", {})


def status_error(code: int, body: dict | None = None) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/systemone")
    resp = httpx.Response(code, json=body or {}, request=req)
    return httpx.HTTPStatusError(f"HTTP {code}", request=req, response=resp)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize("exc,words", [
    (status_error(401), "does not know this key"),
    (status_error(403), "does not know this key"),
    (status_error(402), "no credits"),
    (status_error(429), "rate limiting"),
    (status_error(500), "model service has a problem"),
    (status_error(503), "model service has a problem"),
    (httpx.ConnectError("refused"), "can't reach the internet"),
    (httpx.ReadTimeout("slow"), "model service has a problem"),
    (RuntimeError("Model provider returned HTTP 402; no action executed."), "no credits"),
    (RuntimeError("Model connection failed; no action executed."), "can't reach the internet"),
    (SystemExit("TYPESAFE_API_KEY is not set (put it in .env)"), "No model yet"),
])
def test_each_problem_gets_its_sentence(monkeypatch, exc, words):
    monkeypatch.setenv("SPACEDIVE_LANG", "en")
    got = apikey.explain(exc)
    assert got and words in got


def test_the_zero_key_reason_is_passed_on():
    e = status_error(424, {"error": {"message": "ChatGPT plan: Codex isn't signed in. Open Terminal and run: codex login"}})
    assert apikey.explain(e) == "ChatGPT plan: Codex isn't signed in. Open Terminal and run: codex login"


def test_a_provider_error_says_its_own_reason():
    from spacedive.brain import providers

    assert apikey.explain(providers.ProviderError("Gemini: free-tier limit reached for now; try again in a minute.")) \
        == "Gemini: free-tier limit reached for now; try again in a minute."


def test_other_errors_are_not_explained():
    assert apikey.explain(ValueError("bad json")) is None
    assert apikey.explain(status_error(404)) is None
    assert apikey.explain(RuntimeError("something else")) is None


def test_the_same_sentence_at_most_once_a_minute():
    clock = Clock()
    first = apikey.explain(status_error(402), clock=clock)
    assert first
    clock.t += 30
    assert apikey.explain(status_error(402), clock=clock) == ""  # known, already said
    assert apikey.explain(status_error(429), clock=clock)  # a different problem is said at once
    clock.t += 31
    assert apikey.explain(status_error(402), clock=clock) == first


def test_german(german):
    assert "Guthaben ist leer" in apikey.explain(status_error(402))
    assert "nicht ins Internet" in apikey.explain(httpx.ConnectError("x"))
