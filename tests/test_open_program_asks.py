"""Opening an address that downloads or opens an installer or a script (".dmg", ".pkg", ".command", an Automator
workflow …), or a file:, javascript: or network-share address, asks first; a no opens nothing. Ordinary pages open
without a question (spacedive/broker.opens_program, spacedive/act/actions.open_url)."""
from __future__ import annotations

import pytest

from spacedive import broker
from spacedive.act import actions


@pytest.mark.parametrize("target", [
    "https://example.com/Setup.dmg", "https://example.com/get/app.pkg?ref=x", "example.com/tools/install.sh",
    "https://example.com/Run%20me.command", "file:///tmp/a.txt", "javascript:alert(1)", "smb://nas/share",
    "//server/share", "~/Desktop/fix.workflow", "~/Downloads/profile.mobileconfig",
    "https://example.com/x.applescript",
])
def test_programs_installers_scripts_and_file_addresses_are_named(target):
    assert broker.opens_program(target)


@pytest.mark.parametrize("target", [
    "https://apple.com", "notion.app", "https://www.youtube.com/watch?v=x", "https://example.com/apps/",
    "https://example.com/report.pdf", "linkedin.com/in/anna-meier", "",
])
def test_ordinary_pages_are_not(target):
    assert broker.opens_program(target) == ""


def _broker(answer: bool) -> broker.AutoApprover:
    ap = broker.AutoApprover(answer)
    broker.use(broker.Broker(ap, None, policy="risky"))
    return ap


def test_open_url_asks_before_an_installer_and_a_no_opens_nothing(monkeypatch):
    opened = []
    monkeypatch.setattr(actions.subprocess, "Popen", lambda cmd, **kw: opened.append(cmd))
    monkeypatch.setattr(actions, "browser_for_links", lambda: "Safari")
    ap = _broker(False)
    assert actions.open_url("https://example.com/Setup.dmg") is False
    assert opened == [] and ap.asked
    ap = _broker(True)
    assert actions.open_url("https://example.com/Setup.dmg") is True
    assert len(opened) == 1


def test_open_url_opens_a_page_without_a_question(monkeypatch):
    opened = []
    monkeypatch.setattr(actions.subprocess, "Popen", lambda cmd, **kw: opened.append(cmd))
    monkeypatch.setattr(actions, "browser_for_links", lambda: "Safari")
    ap = _broker(False)
    assert actions.open_url("apple.com") is True
    assert opened and opened[0][-1] == "https://apple.com" and not ap.asked
