"""Stop hooks, the stop's lifetime under concurrent stop/new command, and jobs left alone by new commands."""
from __future__ import annotations

import threading
import time

from spacedive import control


def test_stop_runs_every_on_stop_hook_and_swallows_errors(monkeypatch):
    ran = []

    def bad():
        raise RuntimeError("speaker gone")

    monkeypatch.setattr(control, "on_stop", [lambda: ran.append("hush"), bad, lambda: ran.append("disarm")])
    control.cancel_task()
    control.new_task()
    assert ran == ["hush", "disarm"]


def test_concurrent_stop_and_new_command_never_leave_a_stop_without_its_stamp():
    def hammer(first, second):
        for i in range(10_000):
            (first if i % 2 else second)()

    a = threading.Thread(target=hammer, args=(control.cancel_task, control.new_task))
    b = threading.Thread(target=hammer, args=(control.new_task, control.cancel_task))
    import io
    import contextlib

    with contextlib.redirect_stdout(io.StringIO()):  # cancel_task prints a line each time
        a.start(), b.start()
        a.join(), b.join()
    with control._GEN_LOCK:
        assert not control.CANCEL.is_set() or control._STOP_AT[0] is not None
    control.new_task()


def test_a_command_started_after_the_stop_does_not_keep_it_alive(monkeypatch):
    monkeypatch.setattr(control, "STOP_GRACE_S", 0.05)
    control.new_task()
    control.cancel_task()
    g = control.begin_task(control.generation())  # started after the stop, without a new spoken command
    try:
        time.sleep(0.08)
        assert control.cancelled() is False  # the stop was for what ran then; it is over
        assert not control.CANCEL.is_set()
    finally:
        control.end_task(g)
    control.new_task()


def test_a_command_that_ran_at_the_stop_keeps_it(monkeypatch):
    monkeypatch.setattr(control, "STOP_GRACE_S", 0.05)
    g = control.new_task()
    control.begin_task(g)
    try:
        control.cancel_task()
        time.sleep(0.08)
        assert control.cancelled() is True
    finally:
        control.end_task(g)
    control.new_task()


def test_a_new_command_does_not_stop_a_background_job():
    class Agent:
        def __init__(self):
            self.cancel = threading.Event()

    held = {}

    def job():
        held["agent"] = a = Agent()
        control.register(a)

    th = threading.Thread(target=job, name="job-x")
    th.start(), th.join()
    fg = Agent()
    control.register(fg)
    control.new_task()
    assert not held["agent"].cancel.is_set()
    assert fg.cancel.is_set()


def test_stop_background_ends_only_that_job():
    class Agent:
        def __init__(self):
            self.cancel = threading.Event()

    agents, seen = {}, {}

    def job(name):
        agents[name] = a = Agent()
        control.register(a)

    for n in ("job-a", "job-b"):
        th = threading.Thread(target=job, args=(n,), name=n)
        th.start(), th.join()
    fg = Agent()
    control.new_task()
    control.register(fg)
    assert control.stop_background("job-a") == 1
    assert agents["job-a"].cancel.is_set() and not agents["job-b"].cancel.is_set() and not fg.cancel.is_set()

    def check(name):
        seen[name] = control.cancelled()

    for n in ("job-a", "job-b"):
        th = threading.Thread(target=check, args=(n,), name=n)
        th.start(), th.join()
    assert seen == {"job-a": True, "job-b": False}
    assert control.cancelled() is False  # the foreground command goes on
    control.background_over("job-a")
    th = threading.Thread(target=check, args=("job-a",), name="job-a")
    th.start(), th.join()
    assert seen["job-a"] is False


class _Agent:
    def __init__(self):
        self.cancel = threading.Event()


def _on_thread(name, fn):
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("v", fn()), name=name)
    th.start(), th.join()
    return out.get("v")


def test_foreground_stop_leaves_background_work_alone():
    job = _on_thread("job-k", lambda: (lambda a: (control.register(a), a)[1])(_Agent()))
    control.new_task()
    fg = _Agent()
    control.register(fg)
    import contextlib
    import io

    with contextlib.redirect_stdout(io.StringIO()):
        control.cancel_task()
    try:
        assert fg.cancel.is_set() and not job.cancel.is_set()
        assert _on_thread("job-k", control.cancelled) is False  # the job's own checks do not see the foreground stop
        assert control.cancelled() is True
    finally:
        control.new_task()


def test_cancel_agent_stops_just_that_one():
    a, b = _Agent(), _Agent()
    control.register(a), control.register(b)
    assert control.cancel_agent(a) is True and a.cancel.is_set() and not b.cancel.is_set()
    assert control.cancel_agent(object()) is False


def test_a_background_stop_ends_once_its_work_is_gone(monkeypatch):
    """The routines thread is shared: a stop for one routine must not stop the next one for ever."""
    monkeypatch.setattr(control, "STOP_GRACE_S", 0.05)
    holder = {"a": _on_thread("routines", lambda: (lambda a: (control.register(a), a)[1])(_Agent()))}
    control.stop_background("routines")
    time.sleep(0.08)
    assert _on_thread("routines", control.cancelled) is True  # the stopped routine's agent is still alive
    holder.clear()  # its run ended: the agent is gone
    import gc

    gc.collect()
    assert _on_thread("routines", control.cancelled) is False


def test_esc_twice_also_stops_background_work():
    job = _on_thread("job-esc", lambda: (lambda a: (control.register(a), a)[1])(_Agent()))
    check = control.esc_stops(lambda: None, running=lambda: False, speaking=lambda: False)
    assert check() is False and not job.cancel.is_set()  # one Esc: the foreground only (nothing runs there)
    assert check(everything=True) is True and job.cancel.is_set()
    control.background_over("job-esc")
