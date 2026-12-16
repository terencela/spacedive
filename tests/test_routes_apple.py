"""Notes, Reminders, Calendar, Shortcuts and document routes: right dates, plain-word failures, the right shortcut input."""
import subprocess
from pathlib import Path

import pytest

from spacedive.routes import apple, docs, shortcuts


def test_date_script_sets_day_1_before_month():
    lines = apple._date_script("d", "2027-02-10 09:30").splitlines()
    assert lines.index("set day of d to 1") < lines.index("set month of d to 2") < lines.index("set day of d to 10")
    assert lines.index("set day of d to 1") < lines.index("set year of d to 2027")


def _roll(lines: list[str], start: tuple[int, int, int]) -> tuple[int, int, int]:
    """AppleScript's date setters: an impossible day rolls into the next month (31 Jan, month 2 → 3 Mar)."""
    import calendar
    y, m, d = start
    for ln in lines:
        if ln.startswith("set ") and " of d to " in ln:
            part, val = ln[4:].split(" of d to ")
            v = int(val)
            if part == "year":
                y = v
            elif part == "month":
                m = v
            elif part == "day":
                d = v
            else:
                continue
            last = calendar.monthrange(y, m)[1]
            if d > last:
                d, m = d - last, m + 1
    return y, m, d


def test_feb_10_from_jan_31_is_feb_10():
    assert _roll(apple._date_script("d", "2027-02-10 09:30").splitlines(), (2027, 1, 31)) == (2027, 2, 10)


@pytest.mark.parametrize("err,want", [
    (subprocess.TimeoutExpired(["osascript", "-e", 'tell application "Notes" to make new note'], 30), "didn't answer in time"),
    (RuntimeError("0:57: execution error: Not authorized to send Apple events to Notes. (-1743)"), "Privacy & Security › Automation"),
    (RuntimeError("execution error: Notes got an error: Application isn't running. (-600)"), "isn't running"),
    (RuntimeError("execution error: Can’t get list \"Work\". (-1728)\nmore\nlines"), "couldn't find that"),
    (RuntimeError("12:40: execution error: The disk is full. (-34)\nsecond line"), "That didn't work: The disk is full."),
])
def test_plain_error_never_says_the_script(err, want):
    said = apple.plain_error(err, "Notes")
    assert want in said
    assert "osascript" not in said and "tell application" not in said and "\n" not in said


def test_plain_error_in_german(german):
    said = apple.plain_error(RuntimeError("Not authorized to send Apple events to Reminders. (-1743)"))
    assert "Reminders" in said and "Datenschutz & Sicherheit" in said


def test_apple_route_with_bad_args_answers_plainly():
    for args in ("oops", ["x"], 3):
        said = apple.handle("note", chat=lambda *a, **k: {"tool": "note_create", "args": args}, run=lambda s: "")
        assert said == "I couldn't match that to a note, reminder or event."
    said = apple.handle("x", chat=lambda *a, **k: {"tool": "event_create", "args": {}}, run=lambda s: "")
    assert said == "I couldn't match that to a note, reminder or event."


def test_apple_route_says_the_automation_switch():
    def refused(script):
        raise RuntimeError("execution error: Not authorized to send Apple events to Reminders. (-1743)")

    said = apple.handle("x", chat=lambda *a, **k: {"tool": "reminders_list", "args": {}}, run=refused)
    assert "Automation" in said and "Reminders" in said and "tell application" not in said


@pytest.mark.parametrize("said,give", [("run Open URL with https://example.com", "https://example.com"),
                                       ("Timer für 10:30", "10:30"), ("Text an Mama: bin um 10:30 da", "bin um 10:30 da"),
                                       ("Open URL: https://example.com/a", "https://example.com/a"),
                                       ("Open URL https://example.com", "")])
def test_shortcut_input_keeps_urls_and_times(said, give):
    assert shortcuts.match(said, ["Open URL", "Timer", "Text an Mama"])[1] == give


def test_shortcut_failure_is_one_plain_line():
    def slow(name, text):
        raise subprocess.TimeoutExpired(["shortcuts", "run", name, "--input-path", "/tmp/x"], 90)

    said = shortcuts.handle("Tagesplan", names=["Tagesplan"], run=slow)
    assert said == 'The shortcut "Tagesplan" took too long.'

    def broken(name, text):
        raise RuntimeError("Error: The operation couldn’t be completed.\nmore detail")

    said = shortcuts.handle("Tagesplan", names=["Tagesplan"], run=broken)
    assert said.startswith('The shortcut "Tagesplan" failed') and "\n" not in said


def test_docs_says_the_permission_not_no_document(tmp_path):
    def refused(script):
        raise docs.AutomationRefused("System Events")

    with pytest.raises(docs.AutomationRefused):
        docs.front_document(refused, front=lambda: "Preview")
    said = docs.handle("summarise this", find=lambda: docs.front_document(refused, front=lambda: "Preview"))
    assert "System Events" in said and "Automation" in said and "open document" not in said
    f = tmp_path / "a.txt"
    f.write_text("x")
    # Finder may still show the file when only System Events is refused
    got = docs.front_document(lambda s: (_ for _ in ()).throw(docs.AutomationRefused("System Events")) if "AXDocument" in s
                              else str(f), front=lambda: "Finder")
    assert got == Path(f)


def test_docs_osa_turns_minus_1743_into_a_refusal(monkeypatch):
    class R:
        returncode, stdout, stderr = 1, "", "execution error: Not authorized to send Apple events to System Events. (-1743)"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    with pytest.raises(docs.AutomationRefused):
        docs._osa(docs.AX_DOC)
