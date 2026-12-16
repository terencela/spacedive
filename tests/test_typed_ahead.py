"""Keys pressed before a yes/no question opened never answer it (spacedive/broker KeyApprover, TerminalApprover,
spacedive/voice/hotkey press time)."""
from __future__ import annotations

import threading
import time

import pytest

from spacedive import broker, control
from spacedive.broker import KeyApprover, Request, TerminalApprover


@pytest.fixture(autouse=True)
def _no_stop():
    control.CANCEL.clear()
    yield
    control.CANCEL.clear()


def _asking(approver: KeyApprover):
    out: dict = {}
    t = threading.Thread(target=lambda: out.setdefault("answer", approver.ask(Request(kind="click", label="Send"))))
    t.start()
    for _ in range(200):
        if approver.pending:
            break
        time.sleep(0.005)
    return t, out


def test_a_press_from_before_the_question_is_not_its_answer():
    a = KeyApprover(lambda s: None, lambda: None, timeout_s=0.6)
    pressed = time.monotonic()  # the key went down here, its callback runs only after the question opened
    t, out = _asking(a)
    assert a.answer_pending(True, at=pressed) is False  # not consumed: the caller treats it as an ordinary press
    assert a.early_presses == 1
    assert a.pending  # the question still waits
    t.join(2)
    assert out["answer"] is False  # ran out: no


def test_a_press_after_the_question_opened_answers_it():
    a = KeyApprover(lambda s: None, lambda: None, timeout_s=2)
    t, out = _asking(a)
    assert a.answer_pending(True, at=time.monotonic()) is True
    t.join(2)
    assert out["answer"] is True


def test_no_time_means_now():
    a = KeyApprover(lambda s: None, lambda: None, timeout_s=2)
    t, out = _asking(a)
    assert a.answer_pending(True) is True
    t.join(2)
    assert out["answer"] is True


def test_nothing_waiting():
    a = KeyApprover(lambda s: None, lambda: None, timeout_s=1)
    assert a.answer_pending(True, at=time.monotonic()) is False


def test_stopping_the_task_is_a_no():
    a = KeyApprover(lambda s: None, lambda: None, timeout_s=5)
    t, out = _asking(a)
    t0 = time.monotonic()
    control.CANCEL.set()
    t.join(2)
    assert out["answer"] is False and time.monotonic() - t0 < 1.0


class _TTY:
    def __init__(self):
        self.flushed = False

    def isatty(self):
        return True

    def fileno(self):
        return 0


def test_terminal_throws_away_keys_typed_ahead(monkeypatch):
    calls = []
    import termios

    monkeypatch.setattr(termios, "tcflush", lambda fd, how: calls.append((fd, how)))
    monkeypatch.setattr(broker.sys, "stdin", _TTY())
    monkeypatch.setattr(broker, "stdin_ready", lambda timeout_s: True)
    monkeypatch.setattr("builtins.input", lambda prompt: (calls.append("read"), "y")[1])
    assert TerminalApprover().ask(Request(kind="click", label="Send")) is True
    assert calls == [(0, termios.TCIFLUSH), "read"]  # cleared first, then read


def test_terminal_says_no_when_the_buffer_cannot_be_cleared(monkeypatch):
    import termios

    def boom(fd, how):
        raise termios.error(5, "I/O error")

    monkeypatch.setattr(termios, "tcflush", boom)
    monkeypatch.setattr(broker.sys, "stdin", _TTY())
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("must not read keys of unknown age"))
    assert TerminalApprover().ask(Request(kind="click", label="Send")) is False


def test_listener_stamps_the_press_time_before_dispatch(monkeypatch):
    from spacedive.voice import hotkey as h

    got = []
    done = threading.Event()

    def on_press(*, at=None):
        got.append(at)
        done.set()

    t = h.F8HoldListener(on_press, lambda: None)
    before = time.monotonic()
    code = next(iter(t.keys[0].keycodes))
    t.handle("down", code, 0)
    assert done.wait(2)
    assert got[0] is not None and before <= got[0] <= time.monotonic()


def test_old_style_callbacks_still_work():
    from spacedive.voice.hotkey import with_press_time

    seen = []
    with_press_time(lambda: seen.append("x"), 1.0)()
    with_press_time(lambda *, at=None: seen.append(at), 2.0)()
    assert seen == ["x", 2.0]


def test_terminal_says_no_when_nobody_answers(monkeypatch):
    import termios

    monkeypatch.setattr(termios, "tcflush", lambda fd, how: None)
    monkeypatch.setattr(broker.sys, "stdin", _TTY())
    waited = []
    monkeypatch.setattr(broker, "stdin_ready", lambda timeout_s: waited.append(timeout_s) or False)
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("nothing was typed"))
    assert TerminalApprover().ask(Request(kind="click", label="Send")) is False
    assert waited == [broker.TERMINAL_TIMEOUT_S] == [60.0]


def test_two_questions_never_share_one_answer():
    shown = []
    ap = KeyApprover(shown.append, lambda: None, timeout_s=2)
    got = {}

    def first():
        got["first"] = ap.ask(Request(kind="click", label="Send"))

    t = threading.Thread(target=first)
    t.start()
    for _ in range(100):
        if ap.pending:
            break
        time.sleep(0.01)
    t2 = threading.Thread(target=lambda: got.__setitem__("second", ap.ask(Request(kind="click", label="Delete"))))
    t2.start()
    time.sleep(0.1)
    assert len(shown) == 1  # the second question waits; it is not put up over the first
    assert ap.answer_pending(True)
    t.join(2)
    assert got["first"] is True
    for _ in range(100):
        if len(shown) == 2:
            break
        time.sleep(0.01)
    assert len(shown) == 2 and "Delete" in shown[1]
    assert ap.answer_pending(False)
    t2.join(2)
    assert got["second"] is False


def test_the_takeover_watch_is_quiet_while_a_question_waits():
    ap = KeyApprover(lambda text: None, lambda: None, timeout_s=2)
    during = []

    def answer():
        for _ in range(100):
            if ap.pending:
                break
            time.sleep(0.01)
        time.sleep(0.15)  # inside the wait
        during.append(control.quiet())
        ap.answer_pending(True)

    t = threading.Thread(target=answer)
    t.start()
    assert ap.ask(Request(kind="click", label="Send")) is True
    t.join(2)
    assert during == [True]
