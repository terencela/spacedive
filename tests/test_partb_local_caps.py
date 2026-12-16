"""Local models: does the model read images (Ollama /api/show, LM Studio /api/v0), which servers run here. No network."""
from __future__ import annotations

import pytest

from spacedive import doctor, local


class R:
    def __init__(self, data, code=200):
        self.data, self.status_code = data, code

    def json(self):
        return self.data


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(local, "_CAPS", {})
    monkeypatch.delenv("SPACEDIVE_LOCAL_VISION_MODEL", raising=False)
    monkeypatch.delenv("SPACEDIVE_LOCAL_BASE_URL", raising=False)
    monkeypatch.setenv("SPACEDIVE_LOCAL_MODEL", "gemma4")


def test_vision_from_ollama_show():
    seen = []
    caps = local.capabilities("gemma4", post=lambda u, j: seen.append((u, j)) or R({"capabilities": ["completion", "vision"]}),
                              get=lambda u: pytest.fail("not needed"))
    assert "vision" in caps and seen == [("http://127.0.0.1:11434/api/show", {"model": "gemma4"})]
    assert local.vision_model() == "gemma4"  # unset: the text model reads images, so it is used for screenshots


def test_text_only_model_gives_no_vision():
    local.capabilities("gemma4", post=lambda u, j: R({"capabilities": ["completion"]}), get=lambda u: R({}))
    assert local.vision_model() is None


def test_vision_from_lmstudio_models(monkeypatch):
    caps = local.capabilities("qwen-vl", base="http://127.0.0.1:1234/v1", post=lambda u, j: R({}, 404),
                              get=lambda u: R({"data": [{"id": "qwen-vl", "type": "vlm"}]}))
    assert caps == frozenset({"completion", "vision"})


def test_unknown_is_not_cached_and_unknown_model_stays_none():
    assert local.capabilities("x", post=lambda u, j: (_ for _ in ()).throw(OSError()), get=lambda u: R({}, 500)) is None
    assert not local._CAPS and local.vision_model() is None


def test_text_only_vision_model_flagged():
    st = {"enabled": True, "base": "http://127.0.0.1:11434/v1", "model": "gemma4", "vision_model": "llama9:3b",
          "web": False, "reachable": True, "models": ["gemma4:latest", "llama9:3b"], "local_base": True, "vision_sees": False}
    c = {x.id: x for x in doctor.local_checks(st)}["local_vision"]
    assert c.status == "missing" and "can't read images" in c.detail


def test_discover_finds_lmstudio():
    def get(url):
        if ":1234/" in url:
            return R({"data": [{"id": "qwen3-8b"}]})
        raise OSError("refused")

    found = local.discover(get=get)
    assert found == [{"base": "http://127.0.0.1:1234/v1", "port": 1234, "models": ["qwen3-8b"]}]
    st = {"enabled": True, "base": "http://127.0.0.1:11434/v1", "model": "gemma4", "vision_model": None, "web": False,
          "reachable": False, "models": [], "local_base": True, "found": found}
    c = {x.id: x for x in doctor.local_checks(st)}["local"]
    assert "1234" in c.detail and c.fix == "To use it: SPACEDIVE_LOCAL_BASE_URL=http://127.0.0.1:1234/v1"
