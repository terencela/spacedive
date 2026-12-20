"""What the companion and the working bar show: stop is a quiet pause, questions outside a task leave on their own,
unrelated hides never drop a running task's bar, captions are whole words without markdown, Copy gets the answer."""
from __future__ import annotations

from spacedive import lang
from spacedive.pointer import buddy as buddy_mod
from spacedive.pointer.feed import TaskFeed

from tests.test_ui_round3 import FakeBuddy


def cmds(b):
    return [m["cmd"] for m in b.sent]


def test_finish_stopped_shows_a_pause_in_english_never_done():
    b = FakeBuddy()
    with lang.using("en"):
        b.begin("open notes")
        b.sent.clear()
        b.finish("Stopped.")
    assert "done" not in cmds(b)
    assert {"cmd": "companion", "state": "paused", "text": "Stopped"} in b.sent
    assert "dismiss" in cmds(b)
    assert b.feed.id is None  # the panel's card ended too (as "stopped": feed.status_for)


def test_finish_stopped_in_german():
    b = FakeBuddy()
    with lang.using("de"):
        b.begin("öffne Notizen")
        b.sent.clear()
        b.finish("Gestoppt.")
    assert "done" not in cmds(b)
    assert {"cmd": "companion", "state": "paused", "text": "Gestoppt"} in b.sent


def test_finish_done_still_lands():
    b = FakeBuddy()
    b.begin("open notes")
    b.sent.clear()
    b.finish("Opened Notes and started a new note for you.")
    assert "done" in cmds(b)


def test_question_outside_a_task_leaves_with_the_next_idle():
    b = FakeBuddy()
    b.state("heard", "Run the routine Inbox clean-up? § = yes")  # a routine asks; no command is running
    w = [m for m in b.sent if m["cmd"] == "working"]
    assert w and w[-1]["task"] is False
    b.sent.clear()
    b.state("idle")
    assert "dismiss" in cmds(b) and b.phase == "hidden"


def test_working_bar_with_no_task_is_dismissed_on_idle():
    b = FakeBuddy()
    b.phase = "working"  # left over: nothing runs (no feed id)
    b.state("idle")
    assert "dismiss" in cmds(b) and b.phase == "hidden"


def test_unrelated_hide_mid_task_keeps_the_working_bar():
    b = FakeBuddy()
    b.begin("draft an email to Anna")
    b.sent.clear()
    b.state("idle")  # e.g. an approval question was answered and its pill hid
    assert b.sent == [] and b.phase == "working"
    b.finish("Drafted the email to Anna.")
    b.state("idle")  # the task's own end: now the buddy leaves
    assert "hide" in cmds(b) and b.phase == "hidden"


def test_caption_cuts_at_a_word_and_drops_markdown():
    b = FakeBuddy()
    words = "**Your meeting** with `Lena` is at [14:00](https://cal.example) and " + "afterwards " * 40
    b.caption(words)
    text = b.sent[-1]["text"]
    assert len(text) <= 240 and text.endswith("…")
    assert "**" not in text and "`" not in text and "](" not in text
    assert text.startswith("Your meeting with Lena is at 14:00 and")
    assert text[:-1].split()[-1] == "afterwards"  # a whole word before the …


def test_plain_keeps_snake_case_and_short_text_whole():
    assert buddy_mod.plain("# Title\n- use my_file_name") == "Title use my_file_name"
    assert buddy_mod.clip_words("short answer", 240) == "short answer"


def test_landing_card_gets_the_whole_answer_for_copy():
    sent = []
    f = TaskFeed(lambda **m: sent.append(m) or True)
    f.task_start("summarise this page")
    answer = "word " * 300  # 1500 characters
    f.task_end("done", answer)
    end = [m for m in sent if m["cmd"] == "task_end"][-1]
    assert end["text"] == answer
    f.task_start("again")
    f.task_end("done", "x" * 9000)
    assert len([m for m in sent if m["cmd"] == "task_end"][-1]["text"]) == 8000  # the card scrolls; Copy takes it all
