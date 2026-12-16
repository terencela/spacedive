"""Esc stops what runs or speaks; Esc twice stops everything and never quits; idle Esc does nothing."""
from __future__ import annotations

import threading

from spacedive import control


def _key(check, t):
    quit_ = threading.Event()
    key = control.StopKey(on_stop=lambda: None, on_quit=quit_.set, clock=lambda: t[0], quit_window_s=0.6,
                          on_esc=check)
    return key, quit_


def test_esc_while_only_speaking_hushes_the_voice_and_is_used():
    stopped, hushed = threading.Event(), []
    check = control.esc_stops(stopped.set, running=lambda: False, speaking=lambda: True, hush=lambda: hushed.append(1))
    t = [0.0]
    key, quit_ = _key(check, t)
    assert key.esc_pressed() is True
    assert hushed == [1] and not stopped.wait(0.05)  # no task to stop


def test_esc_while_a_task_runs_stops_it():
    stopped, hushed = threading.Event(), []
    check = control.esc_stops(stopped.set, running=lambda: True, speaking=lambda: False, hush=lambda: hushed.append(1))
    t = [0.0]
    key, _ = _key(check, t)
    assert key.esc_pressed() is True and stopped.wait(1.0)
    assert hushed == []


def test_esc_twice_stops_task_and_voice_together_and_never_quits():
    stops, hushed = [], []
    done = threading.Event()

    def stop():
        stops.append(1)
        done.set()

    check = control.esc_stops(stop, running=lambda: True, speaking=lambda: True, hush=lambda: hushed.append(1))
    t = [0.0]
    key, quit_ = _key(check, t)
    key.esc_pressed()
    t[0] = 0.3
    assert key.esc_pressed() is True
    assert done.wait(1.0) and hushed  # the second press hushed the voice as well
    assert not quit_.wait(0.05)


def test_esc_twice_when_idle_does_nothing():
    stopped, hushed = threading.Event(), []
    check = control.esc_stops(stopped.set, running=lambda: False, speaking=lambda: False, hush=lambda: hushed.append(1))
    t = [0.0]
    key, quit_ = _key(check, t)
    assert key.esc_pressed() is False
    t[0] = 0.2
    assert key.esc_pressed() is False
    assert not quit_.wait(0.05) and not stopped.is_set() and hushed == []


def test_esc_check_without_the_new_argument_still_works():
    """An older on_esc callable that takes no argument is still called on the second press."""
    calls = []
    t = [0.0]
    key, quit_ = _key(lambda: calls.append(1) or True, t)
    key.esc_pressed()
    t[0] = 0.1
    assert key.esc_pressed() is True and calls == [1, 1] and not quit_.wait(0.05)


def test_a_broken_speaking_check_never_blocks_esc():
    stopped = threading.Event()

    def bad():
        raise RuntimeError("speaker gone")

    check = control.esc_stops(stopped.set, running=lambda: True, speaking=bad, hush=bad)
    assert check() is True and stopped.wait(1.0)


def test_control_option_esc_twice_still_quits():
    quit_ = threading.Event()
    t = [0.0]
    key = control.StopKey(on_stop=lambda: None, on_quit=quit_.set, clock=lambda: t[0])
    assert key.pressed() == "stop"
    t[0] = 0.3
    assert key.pressed() == "quit" and quit_.wait(1.0)
