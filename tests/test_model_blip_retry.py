"""One server error no longer ends the whole task: the desktop agent asks the model again after a 429/5xx, a
timeout or a dropped connection, at most twice per decision (a timeout once), with a short backoff, and never
when stopped (spacedive/brain/blip.py, spacedive/act/agent.py `_blip_again`). The model call happens before the step runs,
so no step is done twice."""
from __future__ import annotations

import threading

import httpx
import pytest

from spacedive import local
from spacedive.act import agent as agent_mod
from spacedive.brain import blip, http_retry
from spacedive.brain.blip import ModelConnectionError
from spacedive.brain.policy import ModelHTTPError

DONE = {"choice": "DONE", "operation": "DONE"}


def _http(code: int, retry_after: str | None = None) -> ModelHTTPError:
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    headers = {"retry-after": retry_after} if retry_after else {}
    return ModelHTTPError(f"Model provider returned HTTP {code}; no action executed.", request=req,
                          response=httpx.Response(code, request=req, headers=headers))


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(blip, "WAIT_S", (0.0, 0.0))
    monkeypatch.setattr(local, "enabled", lambda: False, raising=False)


def _agent():
    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a.cancel = threading.Event()
    a.state = {"goal": "do it", "history": [], "status": "ready"}
    a.text_model = None
    a.feedback = []
    a._decision_view = lambda screen: screen
    return a


def _seq(monkeypatch, seq):
    calls = []

    def fake(view, goal, history, **kw):
        calls.append(1)
        item = seq[len(calls) - 1]
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(agent_mod, "choose", fake)
    return calls


@pytest.mark.parametrize("err", [_http(500), _http(502), _http(503), _http(429), _http(504),
                                 ModelConnectionError("Model connection failed; no action executed."),
                                 ModelConnectionError("Model connection failed; no action executed.", timeout=True),
                                 httpx.ReadTimeout("read timed out"),
                                 RuntimeError("Gemini returned HTTP 503; nothing was executed.")])
def test_one_server_error_is_asked_again(monkeypatch, err):
    calls = _seq(monkeypatch, [err, DONE])
    assert _agent()._choose({}, {}) == DONE
    assert len(calls) == 2


def test_two_retries_at_most_then_the_error_stands(monkeypatch):
    calls = _seq(monkeypatch, [_http(500), _http(502), _http(503), DONE])
    with pytest.raises(ModelHTTPError):
        _agent()._choose({}, {})
    assert len(calls) == 3


def test_a_timeout_is_tried_once_more_only(monkeypatch):
    t = ModelConnectionError("Model connection failed; no action executed.", timeout=True)
    calls = _seq(monkeypatch, [t, t, DONE])
    with pytest.raises(ModelConnectionError):
        _agent()._choose({}, {})
    assert len(calls) == 2


@pytest.mark.parametrize("err", [_http(401), _http(400), _http(422), _http(429, retry_after="120"),
                                 ValueError("Reached the model-call budget"),
                                 local.LocalDecisionError("Local mode cannot answer this; nothing was executed.")])
def test_lasting_failures_are_not_retried(monkeypatch, err):
    calls = _seq(monkeypatch, [err, DONE])
    with pytest.raises(type(err)):
        _agent()._choose({}, {})
    assert len(calls) == 1


def test_no_retry_after_stop(monkeypatch):
    a = _agent()
    a.cancel.set()
    calls = _seq(monkeypatch, [_http(503), DONE])
    with pytest.raises(ModelHTTPError):
        a._choose({}, {})
    assert len(calls) == 1


def test_the_counter_starts_fresh_for_each_decision(monkeypatch):
    a = _agent()
    _seq(monkeypatch, [_http(500), _http(500), DONE])
    assert a._choose({}, {}) == DONE
    _seq(monkeypatch, [_http(500), _http(500), DONE])
    assert a._choose({}, {}) == DONE


def test_an_unreadable_answer_after_a_blip_still_gets_its_own_retry(monkeypatch):
    monkeypatch.setattr(agent_mod, "CHOICE_RETRY_WAIT_S", (0.0, 0.0))
    calls = _seq(monkeypatch, [_http(502), ValueError("Invalid TypeSafe response"), DONE])
    assert _agent()._choose({}, {}) == DONE
    assert len(calls) == 3


def test_transport_layer_also_tries_a_500_again():
    assert 500 in http_retry.RETRY_STATUS
    sent = []

    def fn():
        sent.append(1)
        return httpx.Response(500 if len(sent) == 1 else 200)

    assert http_retry.send(fn, sleep=lambda s: None).status_code == 200


def test_post_json_keeps_whether_it_timed_out(monkeypatch):
    from spacedive.brain import policy

    def boom(*a, **k):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(policy.CLIENT, "post", boom)
    monkeypatch.setattr("spacedive.brain.llm.check_base", lambda url: None)
    with pytest.raises(ModelConnectionError) as got:
        policy.post_json("https://example.invalid/v1", "k", {})
    assert got.value.timeout and blip.kind(got.value) == "timeout"
    assert "Model connection failed" in str(got.value)
