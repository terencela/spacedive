"""What a smaller build leaves out answers one plain line (spacedive/scope.py); the full build does everything."""
import pytest

from spacedive import scope


def test_full_build_never_says_outside():
    if not scope.FULL:
        pytest.skip("smaller build")
    assert not scope.outside("add a new slide") and not scope.outside("remember that my coffee is black")


@pytest.mark.parametrize("said", ["add a new slide", "put =SUM(A1:A3) in cell B4", "every Monday at 9 open Mail",
                                  "find hotels in Lugano in the background", "remember that my coffee is black",
                                  "create a helper named Max", "show me suggestions", "play 2048", "solve this sudoku",
                                  "what am I holding", "check my Gmail", "add it to my Google Calendar"])
def test_left_out_features_are_outside(said, monkeypatch):
    monkeypatch.setattr(scope, "FULL", False)
    assert scope.outside(said), said


@pytest.mark.parametrize("said", ["open Safari", "go to wikipedia and search for skydiving", "scroll down a page",
                                  "make a note called groceries", "remind me every Monday at 9 to call mom",
                                  "add a meeting every Friday to my calendar", "move my 3 pm meeting to Friday",
                                  "show me how to change the font", "forget it", "draw the door on level 2",
                                  "open Excel", "press command K"])
def test_core_requests_stay_inside(said, monkeypatch):
    monkeypatch.setattr(scope, "FULL", False)
    assert not scope.outside(said), said


def test_the_line_is_plain(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LANG", "en")
    assert scope.line() == "I can't do that here."
