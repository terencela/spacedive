"""The model connections are warmed when listening starts (spacedive/brain/warm.py)."""
from __future__ import annotations

import httpx
import pytest

from spacedive.brain import warm


@pytest.fixture(autouse=True)
def _fresh():
    warm.reset()
    yield
    warm.reset()


class Recorder:
    def __init__(self):
        self.heads = []

    def head(self, url, timeout=None):
        self.heads.append(url)


def test_one_empty_head_per_origin_and_not_again_soon():
    c = Recorder()
    t = [100.0]
    pairs = [(c, "https://openrouter.ai"), (c, "https://api.example.org")]
    assert warm.warm_now(pairs, clock=lambda: t[0]) == ["https://openrouter.ai", "https://api.example.org"]
    assert c.heads == ["https://openrouter.ai/", "https://api.example.org/"]
    t[0] += 5
    assert warm.warm_now(pairs, clock=lambda: t[0]) == []  # warmed 5 s ago: left alone
    t[0] += warm.AGAIN_S
    assert len(warm.warm_now(pairs, clock=lambda: t[0])) == 2


def test_a_failing_host_changes_nothing():
    class Down:
        def head(self, url, timeout=None):
            raise httpx.ConnectError("offline")

    assert warm.warm_now([(Down(), "https://openrouter.ai")]) == ["https://openrouter.ai"]


def test_the_warmed_connection_is_the_one_the_request_uses():
    """A HEAD through a real httpx client opens a pooled connection that the next request on that client reuses."""
    opened = []

    def handler(request: httpx.Request) -> httpx.Response:
        opened.append(request.method)
        assert request.content == b""  # nothing about the screen or the words
        return httpx.Response(405 if request.method == "HEAD" else 200, json={})

    client = httpx.Client(transport=httpx.MockTransport(handler), limits=warm.limits())
    warm.warm_now([(client, "https://openrouter.ai")])
    assert opened == ["HEAD"]
    assert warm.limits().keepalive_expiry == warm.KEEP_S >= 30


def test_targets_follow_the_model_setup(monkeypatch):
    from spacedive.brain import providers

    monkeypatch.setattr(providers, "no_model", lambda: True)
    assert warm.targets() == []
    monkeypatch.setattr(providers, "no_model", lambda: False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "x" * 20)
    origins = {o for _, o in warm.targets()}
    assert origins and all(o.startswith("https://") for o in origins)
    assert not any(providers.SENTINEL_HOST in o for o in origins)


def test_registered_clients_are_warmed_and_forgotten_when_gone(monkeypatch):
    from spacedive.brain import providers

    monkeypatch.setattr(providers, "no_model", lambda: False)
    c = httpx.Client()
    warm.register(c, "https://router.example.org/v1/systemone")
    assert (c, "https://router.example.org") in warm.targets()
    del c
    import gc

    gc.collect()
    assert not any(o == "https://router.example.org" for _, o in warm.targets())


def test_off_and_nothing_to_warm(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_WARM", "off")
    assert warm.listen_started() is None
    monkeypatch.delenv("SPACEDIVE_WARM")
    monkeypatch.setattr(warm, "targets", lambda: [])
    assert warm.listen_started() is None


def test_listen_started_never_blocks(monkeypatch):
    import threading

    gate = threading.Event()

    class Slow:
        def head(self, url, timeout=None):
            gate.wait(2)

    monkeypatch.setattr(warm, "targets", lambda: [(Slow(), "https://openrouter.ai")])
    t = warm.listen_started()
    assert isinstance(t, threading.Thread) and t.is_alive()  # returned at once, the HEAD still waits
    gate.set()
    t.join(2)


def test_the_talk_key_warms(monkeypatch):
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "spacedive" / "main.py").read_text()
    i = src.index("def on_press(*, via_click: bool = False")
    body = src[i:src.index("def on_release()", i)]
    assert "warm.listen_started()" in body and body.index("_screen.prime()") < body.index("warm.listen_started()")
