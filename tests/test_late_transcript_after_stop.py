"""A sentence whose words arrive after a Stop (Esc, the menu, the ×, a tap on the talk key) never starts anything,
not even a late corrected transcript; the next hold or a typed command works as usual (spacedive/main.py
`late_after_stop`, the stop counter in `run_option_space`)."""
from __future__ import annotations

from spacedive import main


def test_no_stop_since_the_key_went_down_keeps_the_words():
    s = {"stops": 2, "heard_from": 2}
    assert not main.late_after_stop(s)


def test_a_stop_after_the_key_went_down_drops_the_words():
    s = {"stops": 3, "heard_from": 2}
    assert main.late_after_stop(s)


def test_a_fresh_session_has_nothing_to_drop():
    assert not main.late_after_stop({})


def test_the_listener_counts_stops_and_marks_each_hold():
    """The wiring in run_option_space: the Stop hook counts, key down and typed text take the count."""
    import inspect

    src = inspect.getsource(main.run_option_space)
    assert 'session["stops"] = session.get("stops", 0) + 1' in src
    assert src.count('session["heard_from"] = session.get("stops", 0)') == 2  # key down and typed text
    head = src.split("def on_final(text: str) -> None:", 1)[1].split("\n", 3)[1]
    assert "late_after_stop(session)" in head  # checked before anything else runs (instant keys included)
