"""The AppleScript route: scripts that reach another app in disguise are refused, and the right app is the target."""
import pytest

from spacedive.coverage import App
from spacedive.routes import script

N = "Notes"


@pytest.mark.parametrize("bad", [
    'tell (application "Terminal") to do script "rm -rf ~"',
    'set t to "Terminal"\ntell application t to do script "ls"',
    'tell application "Notes"\n«event sysoexec» "rm -rf ~"\nend tell',
    'tell application "Notes"\n<<event sysoexec>> "id"\nend tell',
    'tell application "Notes"\nget «class abcd» of note 1\nend tell',
    'using terms from application "Terminal"\ndo script "id"\nend using terms from',
    'tell application "Notes"\nend tell\nget version of application "Terminal"',
    'tell application ("Term" & "inal") to activate',
    'use framework "Foundation"\ncurrent application\'s NSTask\'s launchedTaskWithLaunchPath:"/bin/sh" arguments:{}',
])
def test_disguised_scripts_are_refused(bad):
    assert script.problems(bad, N)


@pytest.mark.parametrize("ok", [
    'tell application "Notes" to get name of every note',
    'tell application "Notes"\nset n to name of note 1\nreturn n\nend tell',
    'tell application "Notes" to make new note with properties {name:"Plan"}',
    'tell application "Notes" to make new note with properties {name:"my app rocks", body:"tell (it) to the application team"}',
    'set d to (current date) as «class isot» as string\ntell application "Notes" to make new note with properties {name:d}',
])
def test_plain_scripts_still_pass(ok):
    assert script.problems(ok, N) == ""


def test_raw_event_is_never_read_only():
    assert script.writes('tell application "Notes"\n«event sysoexec» "id"\nend tell', ["make"], []) != []


def _app(name):
    return App(name=name, path=f"/Applications/{name}.app", scriptable=True)


EXCEL, NUMBERS, WORD, NOTES, MUSIC = (_app("Microsoft Excel"), _app("Numbers"), _app("Microsoft Word"), _app("Notes"),
                                      _app("Music"))
APPS = [EXCEL, NUMBERS, WORD, NOTES, MUSIC]


@pytest.mark.parametrize("said,app", [
    ("add up these numbers in Excel", EXCEL),
    ("write my meeting notes in Word", WORD),
    ("open the budget in Numbers", NUMBERS),
    ("Notes: new note called Plan", NOTES),
    ("make a new note in notes", NOTES),
    ("copy the numbers from Excel into Word", WORD),  # no in/with before Word: the last app named
    ("schreib die Notizen in Word", WORD),
    ("in Microsoft Word, make the title bold", WORD),
    ("Musik lauter", MUSIC),
])
def test_named_app_prefers_the_app_after_in(said, app):
    assert script.named_app(said, APPS) is app


def test_common_words_alone_name_no_app():
    assert script.named_app("add up these numbers", APPS) is None
    assert script.named_app("play some music", APPS) is None
