"""Provider limits: quota vs rate limit, Retry-After, the provider named by host, one retry helper. No network."""
from __future__ import annotations

import httpx
import pytest

from spacedive import apikey
from spacedive.brain import http_retry


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(apikey, "_said", {})
    monkeypatch.setenv("SPACEDIVE_LANG", "en")


def err(code, body=None, url="https://openrouter.ai/api/v1/chat/completions", headers=None):
    req = httpx.Request("POST", url)
    resp = httpx.Response(code, json=body or {}, headers=headers or {}, request=req)
    return httpx.HTTPStatusError(f"HTTP {code}", request=req, response=resp)


def test_429_insufficient_quota_is_no_credits():
    e = err(429, {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}})
    assert apikey._explain_kind(e)[0] == "no_credits"
    assert "no credits" in apikey.explain(e).lower()


def test_gemini_billing_exhausted_is_no_credits():
    e = err(429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "Enable billing to continue"}},
            url="https://generativelanguage.googleapis.com/v1beta/models/x:generateContent")
    assert apikey._explain_kind(e)[0] == "no_credits"


def test_retry_after_seconds_in_line():
    line = apikey.explain(err(429, headers={"Retry-After": "20"}))
    assert "Try again in 20 s." in line and "in a minute" not in line


def test_gemini_host_named():
    line = apikey.explain(err(401, url="https://generativelanguage.googleapis.com/v1beta/models/x"))
    assert line.startswith("Gemini") and "OpenRouter" not in line


def test_local_host_named():
    line = apikey.explain(err(429, url="http://127.0.0.1:11434/v1/chat/completions"))
    assert line.startswith("The local model") and "OpenRouter" not in line


def _seq(*items):
    calls = []

    def fn():
        calls.append(1)
        x = items[min(len(calls), len(items)) - 1]
        if isinstance(x, Exception):
            raise x
        code, headers = x if isinstance(x, tuple) else (x, {})
        return httpx.Response(code, headers=headers, request=httpx.Request("POST", "https://x"))
    return fn, calls


def test_retry_after_is_honoured_up_to_4s():
    waits = []
    fn, calls = _seq((429, {"Retry-After": "2"}), 200)
    assert http_retry.send(fn, sleep=waits.append).status_code == 200
    assert waits == [2.0] and len(calls) == 2


def test_retry_after_over_4s_not_waited():
    waits = []
    fn, calls = _seq((429, {"Retry-After": "30"}), 200)
    assert http_retry.send(fn, sleep=waits.append).status_code == 429
    assert waits == [] and len(calls) == 1


def test_timeout_never_retried_and_connect_error_is():
    fn, calls = _seq(httpx.ReadTimeout("slow"))
    with pytest.raises(httpx.ReadTimeout):
        http_retry.send(fn, sleep=lambda s: None)
    assert len(calls) == 1
    fn, calls = _seq(httpx.ConnectError("refused"), 502, 200)
    assert http_retry.send(fn, sleep=lambda s: None).status_code == 200 and len(calls) == 3


def test_post_json_keeps_the_response(monkeypatch):
    from spacedive.brain import policy

    monkeypatch.setattr(policy.CLIENT, "post", lambda url, json=None, headers=None: httpx.Response(
        429, json={"error": {"code": "insufficient_quota"}}, request=httpx.Request("POST", url)))
    with pytest.raises(RuntimeError) as e:
        policy.post_json("https://openrouter.ai/api/v1/x", "k", {})
    assert isinstance(e.value, httpx.HTTPStatusError) and apikey._explain_kind(e.value)[0] == "no_credits"
