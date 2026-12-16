"""A Stop is for what runs when it is pressed. A leftover stop must not answer the next yes/no question with no,
or refuse every click and key in Live mode until the next spoken command."""
from __future__ import annotations

import threading
import time

from spacedive import control


import pytest


@pytest.fixture(autouse=True)
def _fresh_after():
    yield
    control.new_task()  # the stops here end this thread's generation: later tests start a fresh one


def _reset(monkeypatch):
    control.new_task()
    monkeypatch.setattr(control, "release_held", lambda: [])


def test_stop_with_nothing_running_is_over_after_the_grace(monkeypatch):
    _reset(monkeypatch)
    monkeypatch.setattr(control, "STOP_GRACE_S", 0.05)
    control.cancel_task()
    assert control.cancelled()  # right after the stop: anything in flight stops at its next step
    time.sleep(0.08)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("c", control.cancelled()))  # a Live / panel thread, no command
    t.start()
    t.join()
    assert out["c"] is False and not control.CANCEL.is_set()


def test_running_command_stays_stopped_after_the_grace(monkeypatch):
    _reset(monkeypatch)
    monkeypatch.setattr(control, "STOP_GRACE_S", 0.05)
    seen = {}
    go, done = threading.Event(), threading.Event()

    def task():
        g = control.begin_task(control.generation())
        go.wait(2)
        time.sleep(0.1)  # longer than the grace
        seen["c"] = control.cancelled()
        control.end_task(g)
        done.set()

    threading.Thread(target=task).start()
    time.sleep(0.02)
    control.cancel_task()
    go.set()
    done.wait(2)
    assert seen["c"] is True  # its generation ended with the stop


def test_key_question_after_a_stale_stop_waits_for_the_answer(monkeypatch):
    from spacedive import broker

    _reset(monkeypatch)
    monkeypatch.setattr(control, "STOP_GRACE_S", 0.01)
    control.cancel_task()
    time.sleep(0.03)
    ap = broker.KeyApprover(show=lambda s: None, hide=lambda: None, timeout_s=1.0)
    threading.Timer(0.2, lambda: ap.answer_pending(True)).start()
    out = {}

    def live_question():  # Live mode asks on its own thread: no command started it
        t0 = time.monotonic()
        out["answer"] = ap.ask(broker.Request("click", "Senden"))
        out["waited"] = time.monotonic() - t0

    t = threading.Thread(target=live_question)
    t.start()
    t.join(3)
    assert out["answer"] is True
    assert out["waited"] >= 0.15  # it waited for the yes, it did not answer no at once


def test_stop_during_the_question_is_still_a_no(monkeypatch):
    from spacedive import broker

    _reset(monkeypatch)
    ap = broker.KeyApprover(show=lambda s: None, hide=lambda: None, timeout_s=2.0)
    threading.Timer(0.15, control.cancel_task).start()
    t0 = time.monotonic()
    assert ap.ask(broker.Request("click", "Senden")) is False
    assert time.monotonic() - t0 < 1.0
