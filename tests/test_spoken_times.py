"""Spoken clock times as speech writes them ("ten thirty", "at 10 30", "halb elf") become h:mm, so "move the meeting
to Friday at ten thirty" gets its time (spacedive/spoken_time.normalize, spacedive/act/drag._time)."""
import pytest

from spacedive import spoken_time
from spacedive.act import drag


@pytest.mark.parametrize("said,want", [
    ("move it to Friday at ten thirty", (10, 30)), ("at ten oh five", (10, 5)), ("ten forty-five pm", (22, 45)),
    ("at 10 30", (10, 30)), ("at 1030", (10, 30)), ("half past ten", (10, 30)), ("quarter to eleven", (10, 45)),
    ("a quarter past two", (2, 15)), ("twenty past three", (3, 20)), ("ten to twelve", (11, 50)),
    ("halb elf", (10, 30)), ("halb eins", (12, 30)), ("viertel nach zehn", (10, 15)), ("viertel vor elf", (10, 45)),
    ("zehn Uhr dreißig", (10, 30)), ("um 9 Uhr 15", (9, 15)), ("um zehn", (10, 0)), ("at seven pm", (19, 0)),
    ("eleven o'clock", (11, 0)), ("at 11 o'clock", (11, 0)), ("auf Freitag um halb drei", (2, 30)),
])
def test_spoken_times_are_read(said, want):
    assert drag._time(said) == want


@pytest.mark.parametrize("said", ["ten thirty files", "delete 1030 files", "pay at 1050 CHF", "at 2575", "in ten minutes",
                                  "at ten minutes past", "two weeks later", "move it to Friday"])
def test_other_numbers_stay_as_they_are(said):
    assert spoken_time.normalize(said) == said


def test_a_moved_event_gets_the_spoken_time():
    import datetime as dt

    when = drag.parse_when("to Friday at ten thirty", today=dt.date(2026, 12, 21))
    assert when is not None and when.time == (10, 30)
