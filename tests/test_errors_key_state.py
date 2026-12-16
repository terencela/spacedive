"""Settings' key check says the truth: a key with no credits or over its limit is not shown as working.
Fake OpenRouter only: no request leaves this Mac."""
from __future__ import annotations

import httpx

from spacedive import doctor, settings

KEY = "sk-or-v1-" + "1a2b3c4d" * 8


def fake(key_resp=(200, {"limit": None, "limit_remaining": None, "usage": 1.0}), credits=(100.0, 10.0)):
    def h(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/key"):
            code, data = key_resp
            return httpx.Response(code, json={"data": data} if code == 200 else {"error": {"code": code}})
        if r.url.path.endswith("/credits"):
            return httpx.Response(200, json={"data": {"total_credits": credits[0], "total_usage": credits[1]}})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(h))


def test_no_credits_and_key_limit_are_their_own_states_not_ok():
    assert doctor.validate_key(KEY, fake()) == "ok"
    assert doctor.validate_key(KEY, fake(credits=(5, 4.8))) == "ok"  # low credits still works
    assert doctor.validate_key(KEY, fake((402, {}))) == "no_credits"
    assert doctor.validate_key(KEY, fake(credits=(5, 5))) == "no_credits"
    assert doctor.validate_key(KEY, fake((200, {"limit": 10, "limit_remaining": 0}))) == "key_limit"
    assert doctor.validate_key(KEY, fake((401, {}))) == "invalid"


def test_settings_validate_passes_the_state_through(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_LOCAL", raising=False)
    monkeypatch.setattr(settings, "current", lambda: {})
    assert settings.validate("openrouter", KEY, client=fake(credits=(5, 5))) == "no_credits"
    assert settings.validate("openrouter", KEY, client=fake()) == "ok"
