"""Features, part 2: marks and captions, jobs window, named helpers, morning suggestions, barge-in, spoken replies."""
from __future__ import annotations

import datetime as dt
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from spacedive.modes import explain
from spacedive.pointer import buddy
from spacedive.voice import bargein, tts

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTODO_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setenv("AUTODO_HELPERS", str(tmp_path / "helpers"))
    monkeypatch.setenv("AUTODO_SUGGESTIONS", str(tmp_path / "sugg.json"))
    monkeypatch.setenv("AUTODO_ROUTINES", str(tmp_path / "routines.json"))
    monkeypatch.setenv("AUTODO_NOTIFY", "0")
    monkeypatch.setenv("SPACEDIVE_BUDDY_OFF", "1")
    yield


# ---------- marks and captions ----------

def test_caption_time_follows_length():
    assert buddy.caption_secs("Ja.") == 2.5
    assert 4 < buddy.caption_secs(" ".join(["Wort"] * 10)) < 6
    assert buddy.caption_secs(" ".join(["Wort"] * 200)) == 15.0




def test_walkthrough_rings_each_control_and_captions_answer():
    screen = {"app": "Mail", "title": "Inbox", "actions": [
        {"id": "b1", "kind": "click", "label": "Antworten", "rect": {"x": 100, "y": 50, "w": 40, "h": 20}}]}
    rings, caps, pointed = [], [], []
    said = explain.handle("Wie antworte ich?", observe=lambda: screen, screenshot=lambda: "",
                          model=lambda *a: {"answer": "Klicke auf «Antworten».", "steps": [{"id": "b1", "say": "Hier"}]},
                          point=lambda x, y, label: pointed.append((x, y)), mark=lambda r, s, label="": rings.append(r),
                          caption=caps.append)
    assert said == "Klicke auf «Antworten»."
    assert rings == [{"x": 100, "y": 50, "w": 40, "h": 20}] and pointed == [(120, 60)]
    assert caps == ["Klicke auf «Antworten»."]




# ---------- jobs window ----------



def test_menubar_has_jobs_item():
    from spacedive.voice.menubar import JOBS_TITLE, MenuBar

    assert JOBS_TITLE in MenuBar(lambda: None, lambda: None, on_jobs=lambda: None).titles()
    assert JOBS_TITLE not in MenuBar(lambda: None, lambda: None).titles()


# ---------- named helpers ----------











# ---------- morning suggestions ----------

SUGG = {"greeting": "Heute hast du zwei Termine.", "suggestions": [
    {"say": "Unterlagen fürs 10-Uhr-Meeting öffnen", "command": "Öffne die Unterlagen für das Meeting um 10"},
    {"say": "Posteingang aufräumen", "command": "Räum den Posteingang auf"},
    {"say": "Notiz mit offenen Punkten", "command": "Schreib eine Notiz mit den offenen Punkten"}]}










# ---------- barge-in and voice ----------

def test_barge_in_needs_sustained_speech():
    run = bargein.LoudRun(threshold=0.05, needed=3)
    loud, quiet = np.full(800, 0.2, dtype=np.float32), np.zeros(800, dtype=np.float32)
    assert not run.feed(loud) and not run.feed(loud)
    assert not run.feed(quiet)  # a click or a cough resets it
    assert not run.feed(loud) and not run.feed(loud) and run.feed(loud)


def test_talk_key_stops_speech(monkeypatch):
    from spacedive import main

    class Sp:
        stopped = False

        def speaking(self):
            return True

        def interrupt(self):
            Sp.stopped = True

    monkeypatch.setattr(main, "_caption", lambda t: None)
    main._barge_in(Sp())
    assert Sp.stopped


def test_german_answers_get_a_german_voice():
    assert tts.is_german("Klicke auf «Antworten».")
    assert tts.is_german("Läuft im Hintergrund.")
    assert not tts.is_german("Opening Safari.")


@pytest.mark.skipif(not (ROOT / "apps/mac/scripts/autodo").exists(), reason="developer launcher not in this copy")
def test_launcher_speaks_by_default():
    src = (ROOT / "apps/mac/scripts/autodo").read_text()
    assert 'AUTODO_VOICE:-on' in src and "FEEDBACK=voice" in src and "PERSONA=${PERSONA:-plain}" in src
