"""Website runs: one run's dead elements and pending rules never leak into the next; site rules live in the data folder."""
import os

from spacedive import config
from spacedive.modes import web


class FakeBrowser:
    def __init__(self, *a, **k):
        pass

    def observe(self, screenshot=False):
        return {"actions": [], "fingerprint": "x", "url": "https://example.com"}

    def close(self):
        pass


def test_state_is_per_run(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "ConfinedBrowser", FakeBrowser)
    monkeypatch.setattr(web, "RULES_FILE", tmp_path / "rules.json")
    monkeypatch.setattr(web.escalate, "enabled", lambda: False)
    a = web.WebAgent("find x", url="https://example.com")
    a._dead_nodes.add(7)
    a._pending_rules.append("never click ads")
    a._unblocked.add("fp")
    a._recent_nodes.append((1, "u"))
    a._last_cycle.append("c")
    b = web.WebAgent("find y", url="https://example.com")
    assert b._dead_nodes == set() and b._pending_rules == [] and b._unblocked == set()
    assert b._recent_nodes == [] and b._last_cycle == []
    assert web.WebAgent._dead_nodes == set() and web.WebAgent._pending_rules == []


def test_rules_file_is_in_the_data_folder():
    if not os.environ.get("SPACEDIVE_RULES_FILE"):
        assert web.RULES_FILE == config.DATA / "runs" / "rules.json"
        assert web.RULES_FILE.is_absolute()
