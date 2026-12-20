"""Spoken rules (spacedive/rules.py): parsed from English and German, saved only after a spoken yes, kept in Application
Support, managed by voice and by `spacedive rules`, the newer or more specific rule wins, and the guards (no loop,
cooldown, at most N firings a minute, one event fires once, nothing while a task runs). Mocked triggers only: no
microphone, no screen, no real app."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from spacedive import main, rules
from spacedive.voice import claps

APPS = ["Slack", "Mail", "Notes", "Safari", "Visual Studio Code", "Microsoft Teams", "Notizen", "Music"]


@pytest.fixture(autouse=True)
def rules_file(tmp_path, monkeypatch):
    p = tmp_path / "rules.json"
    monkeypatch.setenv("SPACEDIVE_RULES", str(p))
    monkeypatch.setattr(rules, "_apps", lambda: APPS)
    monkeypatch.setattr(rules, "_ENGINE", [None])
    rules._FROM_RULE.clear()
    yield p
    rules._FROM_RULE.clear()


def say(text, **kw):
    h = rules.hear(text, **kw)
    return None if h is None else (h.goal or h.say)


def make(text):
    """Says a rule and yes; returns the saved rule."""
    line = say(text)
    assert line and line.endswith(("Say yes.", "Sag ja.")), line
    assert say("yes").startswith(("Saved", "Gespeichert"))
    return rules.load().rules[-1]


# ---------------------------------------------------------------- parsing

@pytest.mark.parametrize("text, want", [
    ("whenever I open Slack, mute notifications", ("app", "Slack", 0, "mute notifications")),
    ("whenever I open slack mute notifications", ("app", "Slack", 0, "mute notifications")),
    ("when I say 'focus', close Twitter and start a 25-minute timer",
     ("phrase", "focus", 0, "close Twitter and start a 25-minute timer")),
    ("when I say focus close Twitter and start a 25-minute timer",
     ("phrase", "focus", 0, "close Twitter and start a 25-minute timer")),
    ("every time I open Mail, show only unread messages", ("app", "Mail", 0, "show only unread messages")),
    ("each time I switch to Visual Studio Code then turn on do not disturb",
     ("app", "Visual Studio Code", 0, "turn on do not disturb")),
    ("When I clap twice, open Notes.", ("sound", "clap", 2, "open Notes")),
    ("when I clap, pause the music", ("sound", "clap", 0, "pause the music")),
    ("when I clap once: play music", ("sound", "clap", 1, "play music")),
    ("if I snap my fingers, take a screenshot", ("sound", "clap", 0, "take a screenshot")),
    ("on a double clap, open Notes", ("sound", "clap", 2, "open Notes")),
    ("open Notes when I clap twice", ("sound", "clap", 2, "open Notes")),
    ("mute notifications whenever I open Slack", ("app", "Slack", 0, "mute notifications")),
    ("from now on, whenever I open Mail, show unread only", ("app", "Mail", 0, "show unread only")),
    ("Immer wenn ich Slack öffne, schalte die Mitteilungen stumm", ("app", "Slack", 0, "schalte die Mitteilungen stumm")),
    ("wenn ich „Fokus“ sage, schliesse Twitter und starte einen Timer",
     ("phrase", "Fokus", 0, "schliesse Twitter und starte einen Timer")),
    ("wenn ich Fokus sage, schliesse Twitter", ("phrase", "Fokus", 0, "schliesse Twitter")),
    ("wenn ich sage Fokus, schliesse Twitter", ("phrase", "Fokus", 0, "schliesse Twitter")),
    ("jedes Mal wenn ich Mail öffne, zeig nur ungelesene", ("app", "Mail", 0, "zeig nur ungelesene")),
    ("wenn ich zweimal klatsche, öffne Notizen", ("sound", "clap", 2, "öffne Notizen")),
    ("wenn ich klatsche dann pausiere die Musik", ("sound", "clap", 0, "pausiere die Musik")),
    ("öffne Notizen, wenn ich zweimal klatsche", ("sound", "clap", 2, "öffne Notizen")),
    ("wenn ich zu Slack wechsle, schalte stumm", ("app", "Slack", 0, "schalte stumm")),
])
def test_rules_in_english_and_german(text, want):
    r = rules.parse(text, APPS)
    assert r is not None and (r.kind, r.value, r.count, r.goal) == want


@pytest.mark.parametrize("text", [
    "open Slack", "when is my next meeting?", "when I open Slack, what happens?", "remind me when I get home to call mom",
    "if I go to Safari, what's the shortcut", "when I was a kid I liked trains", "say hello", "focus", "",
    "when I open Slack", "wann ist mein nächster Termin", "wenn ich Zeit habe, ruf Anna an"])
def test_other_sentences_are_not_rules(text):
    assert rules.parse(text, APPS) is None


def test_ordinary_commands_pass_through():
    for text in ("open Slack", "what time is it", "send the mail to Anna", "focus"):
        assert rules.hear(text, apps=APPS) is None


# ---------------------------------------------------------------- confirmation and storage

def test_a_rule_is_saved_only_after_yes(rules_file):
    line = say("whenever I open Slack, mute notifications")
    assert line == 'New rule: when you open Slack: mute notifications. Save it? Say yes.'
    assert rules.load().rules == []
    assert say("yes") == "Saved: when you open Slack: mute notifications."
    st = rules.load()
    assert [(r.id, r.kind, r.value, r.goal) for r in st.rules] == [("1", "app", "Slack", "mute notifications")]
    assert st.pending is None
    assert json.loads(rules_file.read_text())["rules"][0]["said"] == "whenever I open Slack, mute notifications"


def test_no_drops_it_and_anything_else_is_handled_as_usual():
    say("when I clap twice, open Notes")
    assert say("no") == "Not saved."
    assert rules.load().rules == [] and rules.load().pending is None
    say("when I clap twice, open Notes")
    assert rules.hear("open Safari") is None  # the question is over; the sentence goes on as a command
    assert rules.load().pending is None
    assert rules.hear("yes") is None  # a late yes saves nothing


def test_the_question_expires():
    say("when I clap twice, open Notes", now=1000.0)
    assert rules.hear("yes", now=1000.0 + rules.PENDING_S + 1) is None
    assert rules.load().rules == []


@pytest.mark.parametrize("yes", ["yes", "Yes.", "ja", "okay", "yes, save it", "genau", "oui", "sì"])
def test_ways_to_say_yes(yes):
    say("when I clap twice, open Notes")
    assert say(yes).startswith(("Saved", "Gespeichert", "Enregistr", "Salvat"))


def test_german_lines(german):
    assert say("immer wenn ich Mail öffne, zeig nur ungelesene") == \
        "Neue Regel: wenn du Mail öffnest: zeig nur ungelesene. Speichern? Sag ja."
    assert say("ja") == "Gespeichert: wenn du Mail öffnest: zeig nur ungelesene."
    assert say("welche Regeln habe ich") == "Eine Regel: 1, wenn du Mail öffnest: zeig nur ungelesene."


def test_kept_in_application_support_never_in_documents(monkeypatch, tmp_path):
    monkeypatch.delenv("SPACEDIVE_RULES")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("SPACEDIVE_HOME", "AUTODO_HOME", "SPACEDIVE_HOME"):
        monkeypatch.delenv(name, raising=False)
    support = tmp_path / "Library" / "Application Support" / "Spacedive"
    assert rules.path() == support / "rules.json"
    (tmp_path / "Documents" / "Spacedive").mkdir(parents=True)
    monkeypatch.setenv("SPACEDIVE_HOME", str(tmp_path / "Documents" / "Spacedive"))
    assert rules.path() == support / "rules.json"  # a checkout in Documents still keeps rules in Application Support
    monkeypatch.setenv("SPACEDIVE_HOME", str(support))
    assert rules.path() == support / "rules.json"


def test_risky_goal_says_it_still_asks():
    line = say("when I say ship it, send the report to the team")
    assert "I'll still ask before anything is sent, deleted or paid." in line


def test_damaged_file_is_no_rules(rules_file):
    rules_file.write_text("{not json")
    assert rules.load().rules == []
    assert rules.hear("open Safari") is None


# ---------------------------------------------------------------- managing by voice

def test_list_delete_pause_resume_by_voice():
    make("whenever I open Slack, mute notifications")
    make("when I say focus, close Twitter")
    assert say("what rules do I have") == ('2 rules: 1, when you open Slack: mute notifications; '
                                          '2, when you say "focus": close Twitter.')
    assert say("pause the Slack rule") == "Paused: when you open Slack: mute notifications."
    assert "(paused)" in say("list my rules")
    assert say("resume the Slack rule") == "Back on: when you open Slack: mute notifications."
    assert say("pause rules").startswith("Rules paused.")
    assert rules.load().paused and say("what rules do I have").startswith("All rules are paused.")
    assert say("focus") is None  # paused: the words are an ordinary command again
    assert say("resume rules") == "Rules are back on."
    assert say("delete the Slack rule") == "Deleted: when you open Slack: mute notifications."
    assert say("delete rule 1") == 'Deleted: when you say "focus": close Twitter.'
    assert say("what rules do I have").startswith("You have no rules yet.")
    assert say("delete the Slack rule") == "You have no rules."


def test_delete_needs_one_match_and_all_needs_yes():
    make("whenever I open Slack, mute notifications")
    make("whenever I open Mail, mute notifications")
    assert say("delete the mute notifications rule").startswith("Several rules match: 1, when you open Slack")
    assert say("delete the Teams rule") == 'I can\'t find a rule for "Teams".'
    assert say("delete all rules") == "Delete all 2 rules? Say yes."
    assert len(rules.load().rules) == 2
    assert say("yes") == "All 2 rules deleted."
    assert rules.load().rules == []


def test_german_management(german):
    make("immer wenn ich Slack öffne, schalte stumm")
    assert say("lösche die Slack-Regel") == "Gelöscht: wenn du Slack öffnest: schalte stumm."
    make("wenn ich zweimal klatsche, öffne Notizen")
    assert say("Regeln pausieren").startswith("Regeln pausiert.")
    assert say("Regeln wieder an") == "Regeln laufen wieder."


# ---------------------------------------------------------------- which rule wins

def test_the_newer_rule_for_the_same_trigger_replaces_the_older():
    make("whenever I open Slack, mute notifications")
    line = say("whenever I open Slack, set my status to busy")
    assert line.endswith("It replaces: mute notifications. Save it? Say yes.")
    say("yes")
    assert [(r.value, r.goal) for r in rules.load().rules] == [("Slack", "set my status to busy")]


def test_the_more_specific_clap_rule_wins_then_the_newer():
    make("when I clap, pause the music")
    make("when I clap twice, open Notes")
    ran = []
    eng = rules.Engine(lambda goal, rule: ran.append(goal), clock=lambda: 100.0)
    eng.run = None  # no thread: just which rule
    assert eng.pick("sound", "clap", 2).goal == "open Notes"  # a double clap: the "clap twice" rule
    assert eng.pick("sound", "clap", 1).goal == "pause the music"  # a single clap: only the "when I clap" rule fits
    make("when I clap once, play the radio")
    assert eng.pick("sound", "clap", 1).goal == "play the radio"  # more specific than "when I clap"


# ---------------------------------------------------------------- phrase rules through the normal path

class FakeBrain:
    def __init__(self):
        self.asked = []

    def evaluate(self, utterance, front=None):
        from spacedive.brain.brain import Plan

        self.asked.append(utterance)
        return Plan(utterance, "none", 0.0)


def test_a_phrase_runs_its_goal_on_the_normal_path(monkeypatch):
    make("when I say focus, close Twitter and start a 25-minute timer")
    brain, ran = FakeBrain(), []
    monkeypatch.setattr(main, "execute", lambda plan, dry=False, speaker=None, commanded=False: ran.append(plan.utterance) or "")
    monkeypatch.setattr(main.fast, "on_final", lambda *a, **k: None)
    assert main.handle(brain, None, "Focus.", dry=False)
    assert brain.asked == ["close Twitter and start a 25-minute timer"] and ran == brain.asked


def test_saying_a_rule_never_runs_anything(monkeypatch):
    brain = FakeBrain()
    said = []
    monkeypatch.setattr(main, "deliver", lambda speaker, u, reply, dry=False: said.append(reply))
    monkeypatch.setattr(main.fast, "on_final", lambda *a, **k: None)
    monkeypatch.setattr(main, "execute", lambda *a, **k: pytest.fail("a rule sentence opened Slack"))
    assert main.handle(brain, None, "whenever I open Slack, mute notifications", dry=False)
    assert main.handle(brain, None, "yes", dry=False)
    assert brain.asked == [] and said[-1].startswith("Saved")


def test_a_rule_goal_never_sets_off_another_phrase_rule():
    make("when I say focus, relax")
    make("when I say relax, open Mail")
    assert say("focus") == "relax"
    assert rules.hear("relax") is None  # its own goal: never matched again, so no chain or loop


def test_the_talk_key_path_answers_rules_before_the_planner(monkeypatch):
    assert main._said_at_once("whenever I open Slack, mute notifications")[0] == "say"
    assert main._said_at_once("yes")[1].startswith("Saved")
    make("when I say focus, close Twitter")
    assert main._said_at_once("focus") == ("goal", "close Twitter")
    from spacedive import read_aloud

    monkeypatch.setattr(read_aloud, "_write_clipboard", lambda t: True)
    main._LAST_REPLY[0] = "the answer"
    try:
        assert main._said_at_once("copy the answer") == ("copy", "Copied.")
    finally:
        main._LAST_REPLY[0] = ""
    assert main._said_at_once("open Safari") is None


# ---------------------------------------------------------------- guards

class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def engine(clock, busy=lambda: False, front=None, listener=None):
    ran = []
    eng = rules.Engine(lambda goal, rule: ran.append(goal), busy=busy, clock=clock, front=front, listener=listener)
    eng.reload(force=True)
    eng._fire_sync = True
    return eng, ran


@pytest.fixture
def sync_run(monkeypatch):
    """Rules run their goal on a thread in the app; here at once."""
    class T:
        def __init__(self, target, args=(), **kw):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(rules.threading, "Thread", T)


def test_app_rule_fires_on_a_switch_not_at_start(sync_run):
    make("whenever I open Slack, mute notifications")
    front = ["Safari"]
    clock = Clock()
    eng, ran = engine(clock, front=lambda: front[0])
    eng.tick()
    assert ran == []  # the app in front at start was not just opened
    front[0] = "Slack"
    eng.tick()
    assert ran == ["mute notifications"]
    eng.tick()
    assert ran == ["mute notifications"]  # still in front: nothing new


def test_cooldown_and_settle_and_busy(sync_run):
    make("whenever I open Slack, mute notifications")
    clock, busy = Clock(), [False]
    eng, ran = engine(clock, busy=lambda: busy[0])
    assert eng.on_app("Slack")
    clock.t += rules.SETTLE_S + 1
    assert not eng.on_app("Slack")  # within its cooldown
    clock.t += rules.COOLDOWN_S["app"]
    busy[0] = True
    assert not eng.on_app("Slack")  # a task runs (perhaps the rule's own): never from inside it
    busy[0] = False
    clock.t += 1
    assert not eng.on_app("Slack")  # just after a task: settling
    clock.t += rules.SETTLE_S
    assert eng.on_app("Slack")
    assert ran == ["mute notifications"] * 2


def test_a_rule_that_opens_its_own_app_cannot_loop(sync_run):
    make("whenever I open Slack, open Slack")
    clock = Clock()
    eng, ran = engine(clock)
    assert eng.on_app("Slack")
    for _ in range(5):  # Slack comes to the front again right away because of the goal itself
        clock.t += 0.5
        assert not eng.on_app("Slack")
    assert ran == ["open Slack"]


def test_at_most_n_firings_a_minute(sync_run, monkeypatch):
    for app in ("Slack", "Mail", "Notes", "Safari", "Music", "Microsoft Teams", "Visual Studio Code"):
        make(f"whenever I open {app}, say hello {app}")
    monkeypatch.setattr(rules, "SETTLE_S", 0.0)
    clock = Clock()
    eng, ran = engine(clock)
    for app in ("Slack", "Mail", "Notes", "Safari", "Music", "Microsoft Teams", "Visual Studio Code"):
        clock.t += 1
        eng.on_app(app)
    assert len(ran) == rules.MAX_PER_MINUTE
    clock.t += 30
    assert not eng.on_app("Slack")  # held
    clock.t += rules.HOLD_S
    assert eng.on_app("Slack")


def test_one_clap_event_fires_once(sync_run):
    make("when I clap twice, open Notes")
    clock = Clock()
    eng, ran = engine(clock)
    ev = claps.ClapEvent(7, 2, 1.0)
    assert eng.on_clap(ev)
    clock.t += 60
    assert not eng.on_clap(ev)  # the same event again (a duplicate delivery)
    assert eng.on_clap(claps.ClapEvent(8, 2, 9.0))
    assert not eng.on_clap(claps.ClapEvent(9, 1, 9.5))  # a single clap has no rule here
    assert ran == ["open Notes", "open Notes"]


def test_pause_everything_stops_rules(sync_run, monkeypatch):
    from spacedive import safety

    make("when I clap twice, open Notes")
    eng, ran = engine(Clock())
    monkeypatch.setattr(safety, "paused", lambda: True)
    assert not eng.on_clap(claps.ClapEvent(1, 2, 1.0))
    assert ran == []


# ---------------------------------------------------------------- listening for claps: opt-in, permission

class FakeListener:
    def __init__(self, err=""):
        self.on, self.err, self.starts, self.stops = False, err, 0, 0

    def start(self):
        self.starts += 1
        if self.err:
            return self.err
        self.on = True
        return ""

    def stop(self):
        self.stops += 1
        self.on = False


def test_the_mic_opens_only_for_a_clap_rule_or_when_asked():
    lis = FakeListener()
    eng = rules.Engine(None, listener=lis)
    rules._ENGINE[0] = eng
    eng.sync()
    assert lis.starts == 0 and not rules.listening_for_claps()
    make("whenever I open Slack, mute notifications")
    assert lis.starts == 0  # an app rule needs no microphone
    assert say("when I clap twice, open Notes").startswith("New rule")
    assert say("yes") == "Saved: when you clap twice: open Notes. I'm listening for claps now."
    assert lis.on and rules.listening_for_claps()
    assert say("stop listening for claps") == "Stopped listening for claps."
    assert not lis.on and rules.load().claps == "off"
    assert say("listen for claps").startswith("Listening for claps.")
    assert lis.on
    assert say("delete the clap rule").startswith("Deleted")
    assert lis.on  # asked for explicitly: stays on until "stop listening for claps"
    say("stop listening for claps")
    assert not lis.on
    say("listen for claps")
    say("pause rules")
    assert not lis.on  # paused rules: the microphone closes too


def test_listen_for_claps_without_a_rule_says_how_to_make_one():
    eng = rules.Engine(None, listener=FakeListener())
    rules._ENGINE[0] = eng
    assert say("listen for claps") == ('Listening for claps. Say "stop listening for claps" to turn it off. There\'s '
                                       'no clap rule yet. Say for example: when I clap twice, open Notes.')


def test_no_microphone_permission_points_to_doctor():
    lis = FakeListener("no_permission")
    eng = rules.Engine(None, listener=lis)
    rules._ENGINE[0] = eng
    line = say("listen for claps")
    assert line == ("Microphone access is off for Spacedive, so I can't listen for claps. Run spacedive doctor to see "
                    "how to turn it on.")
    say("when I clap twice, open Notes")
    assert say("yes").endswith("Run spacedive doctor to see how to turn it on.")
    assert not rules.listening_for_claps()


def test_the_menu_bar_hears_about_it(monkeypatch):
    from spacedive.pointer import buddy

    sent = {}
    b = buddy.Buddy.__new__(buddy.Buddy)
    monkeypatch.setattr(b, "send", lambda **m: sent.update(m) or True, raising=False)
    lis = FakeListener()
    rules._ENGINE[0] = rules.Engine(None, listener=lis)
    rules._ENGINE[0].listening = True
    b.panel_state()
    assert sent["claps"] is True
    swift = (Path(__file__).resolve().parents[1] / "apps/mac/buddy/Panel.swift").read_text()
    assert 'msg["claps"] as? Bool' in swift and "Stop Listening for Claps" in swift and '"claps_off"' in swift
    assert 'return "Listening for claps"' in swift


def test_the_menu_item_turns_it_off(monkeypatch):
    from spacedive.pointer import buddy

    notes = []
    monkeypatch.setattr(buddy, "notice", lambda text: notes.append(text) or True)
    say("listen for claps")
    buddy._on_event({"event": "claps_off"})
    assert rules.load().claps == "off" and notes == ["Stopped listening for claps."]


# ---------------------------------------------------------------- terminal

def test_cli_list_delete_pause(capsys):
    make("whenever I open Slack, mute notifications")
    make("when I clap twice, open Notes")
    assert rules.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "open Slack" in out and "clap twice" in out and "rules.json" in out
    assert rules.main(["pause", "2"]) == 0 and not rules.load().rules[1].enabled
    assert rules.main(["resume", "2"]) == 0 and rules.load().rules[1].enabled
    assert rules.main(["pause"]) == 0 and rules.load().paused
    assert rules.main(["resume"]) == 0 and not rules.load().paused
    assert rules.main(["delete", "Slack"]) == 0
    assert [r.value for r in rules.load().rules] == ["clap"]
    assert rules.main(["delete", "nothing"]) == 2
    assert rules.main(["claps", "off"]) == 0 and rules.load().claps == "off"
    capsys.readouterr()
    assert rules.main(["list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["rules"][0]["count"] == 2


def test_cli_is_wired(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "argv", ["spacedive", "rules", "list"])
    assert main._main() == 0


def test_the_app_starts_the_engine_with_the_talk_key_session():
    src = (Path(__file__).resolve().parents[1] / "spacedive/main.py").read_text()
    body = src[src.index("def run_option_space"):src.index("def _start_rules")]
    assert "rule_engine = _start_rules(s, session, on_typed)" in body and "_said_at_once(text)" in body
