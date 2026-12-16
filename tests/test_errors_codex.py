"""ChatGPT-plan (Codex) failures through the zero-key hook: one try, the plain reason, the caller's deadline.
Fakes only: the real Codex CLI is never run and no request leaves this Mac."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from spacedive import config  # noqa: F401  (reads .env now, before each test clears the keys)
from spacedive.brain import llm, policy, providers


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "TYPESAFE_URL", "GEMINI_API_KEY", "GOOGLE_API_KEY",
              "SPACEDIVE_PROVIDER", "SPACEDIVE_LOCAL", "TEXT_MODEL_BASE_URL", "AUTODO_BATCH", "SPACEDIVE_BATCH",
              "SPACEDIVE_CODEX_BIN"):
        monkeypatch.setenv(k, "")  # recorded, so activate()'s changes are undone after the test
        monkeypatch.delenv(k)
    monkeypatch.setenv("SPACEDIVE_ZERO_KEY", "on")
    providers._status_cache.clear()
    yield
    providers.uninstall()
    providers._status_cache.clear()


def fake_codex(tmp_path: Path) -> Path:
    exe = tmp_path / "bin" / "codex"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    tmp_path.joinpath("bin").chmod(0o755)
    return exe


class FakeCodex:
    """Answers our Codex CLI commands. `exec` fails (exit code) or reports a timeout (None); records each timeout."""

    def __init__(self, exec_exit: int | None = 1):
        self.exec_exit = exec_exit
        self.exec_timeouts: list[float] = []

    def __call__(self, argv, *, timeout=15, input=None, cwd=None):
        if argv[1:3] == ["login", "status"]:
            return subprocess.CompletedProcess(argv, 0, "Logged in using ChatGPT", "")
        if argv[1:3] == ["features", "list"]:
            return subprocess.CompletedProcess(argv, 0, "shell_tool stable true\nunified_exec beta false", "")
        if argv[-3:] == ["mcp", "list", "--json"]:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        if argv[1:3] == ["exec", "--help"]:
            return subprocess.CompletedProcess(argv, 0, "--sandbox --output-last-message", "")
        if "exec" in argv:
            self.exec_timeouts.append(timeout)
            return None if self.exec_exit is None else subprocess.CompletedProcess(argv, self.exec_exit, "", "")
        raise AssertionError(argv)


def _activate(tmp_path, monkeypatch, codex: FakeCodex) -> None:
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(fake_codex(tmp_path)))
    monkeypatch.setattr(providers, "_run", codex)
    assert providers.activate() == "chatgpt"


def test_a_codex_failure_is_not_a_retried_5xx_and_carries_the_reason(tmp_path, monkeypatch):
    codex = FakeCodex(exec_exit=1)
    _activate(tmp_path, monkeypatch, codex)
    with httpx.Client(timeout=25) as c:
        r = c.post(os.environ["TYPESAFE_URL"], json={"state": {}, "questions": {"x": {"type": "choice", "criteria": {"a": None, "b": None}}}})
    assert r.status_code == providers.FAILED_STATUS and r.status_code not in (429, 502, 503, 504, 529)
    assert "Codex CLI stopped" in r.json()["error"]["message"]
    assert len(codex.exec_timeouts) == 1

    codex.exec_timeouts.clear()
    monkeypatch.setattr(policy.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("retried")))
    with pytest.raises(RuntimeError):
        policy.post_json(os.environ["TYPESAFE_URL"], providers.SENTINEL_KEY,
                         {"state": {}, "questions": {"x": {"type": "choice", "criteria": {"a": None, "b": None}}}})
    assert len(codex.exec_timeouts) == 1  # one try, not three


def test_a_signed_out_codex_reaches_the_caller_as_a_plain_line(tmp_path, monkeypatch):
    _activate(tmp_path, monkeypatch, FakeCodex())
    providers._status_cache.clear()
    signed_out = {"path": "x", "login": "out", "ok": False, "why": providers.sign_in_line("out")}
    monkeypatch.setattr(providers, "codex_status", lambda *a, **k: signed_out)
    with pytest.raises(httpx.HTTPStatusError) as e:
        llm.chat_json("route this", "open safari")
    assert e.value.response.status_code == 424
    assert "codex login" in e.value.response.json()["error"]["message"]


def test_codex_never_outlives_the_callers_timeout(tmp_path, monkeypatch):
    codex = FakeCodex(exec_exit=None)  # Codex hangs: our runner reports the timeout as None
    _activate(tmp_path, monkeypatch, codex)
    t0 = time.monotonic()
    with httpx.Client(timeout=4) as c:
        r = c.post(f"{providers.SENTINEL_BASE}/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 424 and "did not answer in time" in r.json()["error"]["message"]
    assert codex.exec_timeouts and max(codex.exec_timeouts) <= 4.0
    assert time.monotonic() - t0 < 2  # the fake returns at once; nothing waited the old 120 s
    assert providers._deadline.get() is None  # the deadline is the request's only


def test_codex_chat_alone_keeps_its_own_cap():
    assert providers._left(providers.CODEX_TIMEOUT_S) == providers.CODEX_TIMEOUT_S
    token = providers._deadline.set(time.monotonic() - 1)
    try:
        with pytest.raises(providers.ProviderError, match="no time left"):
            providers._left(30)
    finally:
        providers._deadline.reset(token)
