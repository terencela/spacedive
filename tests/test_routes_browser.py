"""Browser runs: a hung browser ends the run with a plain line and closes its session."""
import subprocess

import pytest

from spacedive.modes import web_agent
from spacedive.routes import browser as browser_route
from spacedive.routes.browser import Browser, BrowserError


def test_timeout_is_a_browser_error(monkeypatch):
    def hang(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr(browser_route.subprocess, "run", hang)
    b = Browser(exe="/nonexistent/agent-browser")
    with pytest.raises(BrowserError, match="^timed out$"):
        b.snapshot_text()


def test_hung_browser_ends_the_run_and_closes_its_session(monkeypatch):
    closed = []

    class Hung:
        last: list = []

        def __init__(self, *a, **k):
            pass

        def open(self, url):
            raise BrowserError("timed out")

        def close(self):
            closed.append(1)

    monkeypatch.setattr(web_agent, "Browser", Hung)
    said = web_agent.run("open example.com", chat=lambda *a, **k: {"action": "open", "url": "https://example.com"})
    assert said == "The browser stopped answering." and closed == [1]
