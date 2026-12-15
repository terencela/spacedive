"""Live mode stops after a per-session cap and a daily minute budget."""
from spacedive.live import run


def test_daily_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("SPACEDIVE_LIVE_DAILY_MIN", "10")
    monkeypatch.delenv("SPACEDIVE_LIVE_MAX_MIN", raising=False)
    assert run.session_cap() == 15 and run.minutes_left() == 10
    run.add_minutes(4); run.add_minutes(6.5)
    assert run.minutes_left() < 0
