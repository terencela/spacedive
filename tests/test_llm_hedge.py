"""A stalled model call is sent once more and the first answer wins (spacedive/brain/llm.py HEDGE_S)."""
import threading
import time

import httpx

from spacedive.brain import llm


def _client(delays):
    calls = []
    lock = threading.Lock()

    def handler(request):
        with lock:
            n = len(calls)
            calls.append(n)
        time.sleep(delays[min(n, len(delays) - 1)])
        return httpx.Response(200, json={"n": n})

    return llm._HedgedClient(transport=httpx.MockTransport(handler)), calls


def test_fast_call_is_sent_once(monkeypatch):
    monkeypatch.setattr(llm, "HEDGE_S", 0.3)
    c, calls = _client([0.0])
    assert c.post("https://openrouter.ai/api/v1/chat/completions", json={}).json() == {"n": 0}
    time.sleep(0.4)
    assert calls == [0]


def test_stalled_call_is_hedged_and_second_answer_wins(monkeypatch):
    monkeypatch.setattr(llm, "HEDGE_S", 0.2)
    c, calls = _client([3.0, 0.0])
    t = time.time()
    r = c.post("https://openrouter.ai/api/v1/chat/completions", json={})
    assert r.json() == {"n": 1}
    assert time.time() - t < 1.0
    assert len(calls) == 2


def test_other_urls_and_off_switch_not_hedged(monkeypatch):
    monkeypatch.setattr(llm, "HEDGE_S", 0.1)
    c, calls = _client([0.3])
    c.post("https://example.com/other", json={})
    assert calls == [0]
    monkeypatch.setattr(llm, "HEDGE_S", 0)
    c.post("https://openrouter.ai/api/v1/chat/completions", json={})
    assert len(calls) == 2


def test_longer_answers_wait_longer_before_a_second_copy(monkeypatch):
    monkeypatch.setattr(llm, "HEDGE_S", 0.9)
    assert llm.hedge_after({"max_tokens": 400}) == 0.9
    assert llm.hedge_after({"max_tokens": 700}) == 1.8
    assert llm.hedge_after(None) == 1.8


def test_second_copy_goes_to_another_model():
    b = llm.hedge_body({"model": "openai/gpt-6-luna", "reasoning": {"effort": "none"}, "max_tokens": 200})
    assert b["model"] == "google/gemini-3.5-flash-lite" and b["provider"] == {"sort": "latency"} and b["max_tokens"] == 200
