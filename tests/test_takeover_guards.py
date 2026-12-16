"""Takeover readings, own-input window, stop inside the effect wait, draft-only words, selected text."""
import math
import threading

from spacedive import control, safety
from spacedive.act import effect

NAN, INF = math.nan, math.inf
OWN = {"x": -1e9, "y": -1e9, "t": 0.0}


def test_bad_reading_never_a_takeover():
    assert control.moved_by_user((100, 100), (NAN, 0), 1.0, OWN) is False
    assert control.moved_by_user((100, 100), (INF, 0), 1.0, OWN) is False
    assert control.moved_by_user((NAN, 100), (100, 100), 1.0, OWN) is False
    assert control.moved_by_user((100, 100), (300, 100), 1.0, OWN) is True


def test_bad_reading_does_not_poison_trail(monkeypatch):
    monkeypatch.setattr(control, "quiet", lambda now=None: False)
    monkeypatch.setattr(control, "typing", lambda: False)
    t = control.Takeover("quick")
    assert t.feed("move", False, 0.0, (NAN, NAN)) is False
    assert t.feed("move", False, 0.02, (100, 100)) is False
    assert t.feed("move", False, 0.05, (300, 100)) is True
    t2 = control.Takeover("quick")
    assert t2.feed("move", False, 0.0, (INF, 5)) is False


def test_poll_loop_skips_bad_readings():
    reads = iter([(100, 100), (NAN, NAN), (INF, 0), (101, 100)])
    fired = []
    w = control.takeover_watch(every_s=0.001, read=lambda: next(reads), on_takeover=lambda: fired.append(1),
                               preset="steady", use_tap=False)

    def stop_after():
        w._stop.wait(0.2)
        w._stop.set()
    threading.Thread(target=stop_after, daemon=True).start()
    try:
        w._loop()
    except StopIteration:
        pass
    assert fired == []


def test_own_input_only_from_system_events(monkeypatch):
    control.expect_own_input(5.0)
    se = lambda: 4242
    assert control.own_event("key", False, 0, se_pid=se) is False
    assert control.own_event("key", False, 777, se_pid=se) is False
    assert control.own_event("key", False, 4242, se_pid=se) is True
    assert control.own_event("key", False, 0, se_pid=lambda: 0) is True  # System Events unknown: old behaviour
    assert control.own_event("click", False, 4242, se_pid=se) is False


def test_system_events_pid_cached_and_refreshed(monkeypatch):
    monkeypatch.setattr(control, "_SE_PID", {"pid": 0, "checked": -1e9})
    calls = []
    find = lambda: calls.append(1) or 55
    assert control.system_events_pid(find, alive=lambda p: True, now=0.0) == 55
    assert control.system_events_pid(find, alive=lambda p: True, now=1.0) == 55
    assert len(calls) == 1
    assert control.system_events_pid(lambda: 66, alive=lambda p: False, now=2.0) == 66


def test_effect_watch_stops_when_task_stopped():
    marks = iter([1, 1, 1, 2])
    flag = [False]

    def mark():
        flag[0] = True  # stopped after the first look
        return next(marks)
    got = effect.watch(mark, 1, wait_s=5, sleep=lambda s: None, stopped=lambda: flag[0])
    assert got is None
    assert effect.watch(lambda: 2, 1, wait_s=1, sleep=lambda s: None, stopped=lambda: False) is True


def test_stop_for_takeover_on_job_thread_stops_only_that_job(monkeypatch):
    class A:
        def __init__(self):
            self.cancel = threading.Event()
    fg, job = A(), A()
    called = []
    monkeypatch.setattr(control, "cancel_task", lambda: called.append("fg") or 0)
    control.register(fg)
    out = {}

    def run():
        control.register(job)
        out["n"] = control.stop_for_takeover()
    th = threading.Thread(target=run, name="job-x1")
    th.start(); th.join()
    assert job.cancel.is_set() and not fg.cancel.is_set() and called == []
    control.stop_for_takeover()
    assert called == ["fg"]
    control._BG_STOPPED.pop("job-x1", None)


def test_draft_only_words():
    yes = ["write Anna but don't send it", "do not send", "just a draft please", "only a draft",
           "save as draft", "reply without sending", "bitte nicht senden", "nur als Entwurf", "nicht abschicken",
           "écris à Paul sans envoyer", "solo una bozza", "senza inviare", "no lo envíes", "sin enviarlo",
           "don’t post it"]
    no = ["send Anna the report", "write Anna and send it", "open Mail", "draft and send to Bob"]
    for g in yes:
        assert safety.draft_only(g), g
    for g in no:
        assert not safety.draft_only(g), g


def test_selection_for_only_when_asked():
    read = lambda: "a\tb"
    assert safety.selection_for("translate the selected text", read) == "a\tb"
    assert safety.selection_for("chart this text", read) == "a\tb"
    assert safety.selection_for("übersetze den markierten Text", read) == "a\tb"
    assert safety.selection_for("open Mail", lambda: (_ for _ in ()).throw(AssertionError("read"))) == ""
    assert len(safety.selection_for("the selection", lambda: "x" * 5000)) == 2000
    assert safety.selection_for("the selection", lambda: (_ for _ in ()).throw(RuntimeError())) == ""
