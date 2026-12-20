"""Replies in the user's language: detection rules, the approval dialog in both languages, replies of memory,
jobs, helpers and suggestions in German and English. Fakes only: no dialog, no app, no model."""
from __future__ import annotations

import datetime as dt
import threading
import time

import pytest

from spacedive import broker, lang

REAL_MAC_LANGUAGE = lang.mac_language


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in ("SPACEDIVE_LANG", "AUTODO_LANG", "SPACEDIVE_LANG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(lang, "mac_language", lambda: None)  # never read this Mac's settings in tests
    monkeypatch.setenv("AUTODO_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setenv("AUTODO_HELPERS", str(tmp_path / "helpers"))
    monkeypatch.setenv("AUTODO_SUGGESTIONS", str(tmp_path / "sugg.json"))
    monkeypatch.setenv("AUTODO_ROUTINES", str(tmp_path / "routines.json"))
    monkeypatch.setenv("AUTODO_ALWAYS", str(tmp_path / "approvals.json"))
    monkeypatch.setenv("AUTODO_NOTIFY", "0")
    yield


def speak(code: str, monkeypatch) -> None:
    monkeypatch.setenv("SPACEDIVE_LANG", code)


def wait(job) -> None:
    for _ in range(100):
        if job.status != "running":
            return
        time.sleep(0.02)


# ---------- how the language is chosen ----------

@pytest.mark.parametrize("text, code", [
    ("öffne Safari", "de"),
    ("Merk dir: Kaffee schwarz", "de"),
    ("mach Vorschlag 2", "de"),
    ("such Wetter in Zürich", "de"),
    ("Strasse", None),
    ("open Safari and search the weather", "en"),
    ("remember that my calendar is called Work", "en"),
    ("do suggestion 2", "en"),
    ("what do you suggest", "en"),
    ("create a helper named Max for research", "en"),
    ("Spotify", None),
    ("Tagesplan", None),
    ("", None),
])
def test_detect(text, code):
    assert lang.detect(text) == code


def test_order_heard_then_env_then_mac_then_english(monkeypatch):
    assert lang.current() == "en"                         # nothing known: English
    monkeypatch.setattr(lang, "mac_language", lambda: "de")
    assert lang.current() == "de"                         # macOS preferred language
    speak("en", monkeypatch)
    assert lang.current() == "en"                         # SPACEDIVE_LANG beats macOS
    lang.heard("öffne Safari")
    assert lang.current() == "de"                         # what was just said beats both
    lang.heard("Spotify")                                 # no signal: the set language (here English), never the last one
    assert lang.current() == "en"
    lang.heard("open the downloads folder")
    assert lang.current() == "en"


def test_env_aliases_and_t(monkeypatch):
    monkeypatch.setenv("AUTODO_LANG", "de-CH")
    assert lang.current() == "de" and lang.t("Läuft: {n}.", "Running: {n}.", n="X") == "Läuft: X."
    monkeypatch.setenv("SPACEDIVE_LANG", "en")
    assert lang.t("Läuft: {n}.", "Running: {n}.", n="{odd}") == "Running: {odd}."  # values are not re-parsed
    assert lang.say_in() == "English"


def test_mac_language_parses_defaults_output(monkeypatch):
    import subprocess

    monkeypatch.setattr(lang, "mac_language", REAL_MAC_LANGUAGE)  # the real function, with a fake `defaults`

    lang.mac_language.cache_clear()
    out = '(\n    "de-CH",\n    "en-CH"\n)\n'
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    try:
        assert lang.mac_language() == "de"
        lang.mac_language.cache_clear()
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, '(\n    "fr-CH"\n)\n', ""))
        assert lang.mac_language() == "fr"  # every language now, not only German/English
    finally:
        lang.mac_language.cache_clear()




# ---------- approval dialog ----------

@pytest.mark.parametrize("out, answer", [
    ("button returned:Allow once, gave up:false", True),
    ("button returned:Always allow, gave up:false", "always"),
    ("button returned:Not now, gave up:false", "not_now"),
    ("button returned:Einmal erlauben, gave up:false", True),
    ("button returned:Immer erlauben, gave up:false", "always"),
    ("button returned:Nicht jetzt, gave up:false", "not_now"),
    ("button returned:, gave up:true", False),
    ("", False),
])
def test_dialog_answer_parses_in_both_languages(out, answer):
    assert broker.parse_dialog(out) == answer


def test_dialog_failure_is_no():
    assert broker.parse_dialog("button returned:Allow once", returncode=1) is False


def test_dialog_and_pill_in_the_current_language(monkeypatch):
    req = broker.Request("type", "Betreff", detail="Hallo")
    speak("en", monkeypatch)
    script = broker.dialog_script(req)
    assert '{"Not now", "Always allow", "Allow once"}' in script and 'default button "Not now"' in script
    assert req.question() == 'Type: Betreff "Hallo"?' and 'Type: Betreff \\"Hallo\\"?' in script
    shown = []
    ap = broker.KeyApprover(shown.append, lambda: None, timeout_s=0.01)
    ap.ask(broker.Request("click", "Send"))
    assert shown == ["Click: Send? § = yes"]
    speak("de", monkeypatch)
    assert '{"Nicht jetzt", "Immer erlauben", "Einmal erlauben"}' in broker.dialog_script(req)
    assert req.question() == "Tippen: Betreff «Hallo»?"


class Once:
    """Answers "always" the first time, then fails the test if asked again."""

    def __init__(self) -> None:
        self.asked = 0

    def ask(self, req):
        self.asked += 1
        return "always" if self.asked == 1 else False


def test_always_allow_is_the_same_in_both_languages(monkeypatch):
    from spacedive.routes import shortcuts

    ap = Once()
    broker.use(broker.Broker(ap, policy="ask"))
    ran = []
    speak("en", monkeypatch)
    assert shortcuts.handle("Tagesplan", names=["Tagesplan"], run=lambda n, t: ran.append(n) or "") == 'Shortcut "Tagesplan" ran.'
    speak("de", monkeypatch)
    assert shortcuts.handle("Tagesplan", names=["Tagesplan"], run=lambda n, t: ran.append(n) or "") == "Kurzbefehl «Tagesplan» ist gelaufen."
    assert ap.asked == 1 and ran == ["Tagesplan", "Tagesplan"]
    assert broker.always_allowed() == {"shortcuts|shortcut|kurzbefehl … ausführen"}  # remembered per app


def test_apple_labels_and_key(monkeypatch):
    from spacedive.routes import apple

    ap = Once()
    broker.use(broker.Broker(ap, policy="ask"))
    now = dt.datetime(2026, 12, 14, 9, 0)
    call = lambda *a, **k: {"tool": "note_create", "args": {"title": "Einkauf", "body": "Milch"}}  # noqa: E731
    speak("en", monkeypatch)
    assert apple.handle("make a note", chat=call, run=lambda s: "", now=now) == 'Done: note "Einkauf" created.'
    speak("de", monkeypatch)
    assert apple.handle("mach eine Notiz", chat=call, run=lambda s: "", now=now) == "Erledigt: Notiz «Einkauf»."
    assert ap.asked == 1


# ---------- replies ----------















SUGG = {"greeting": "Busy day.", "suggestions": [{"say": "Open the meeting notes", "command": "open the meeting notes"},
                                                 {"say": "Tidy the inbox", "command": "tidy the inbox"}]}


